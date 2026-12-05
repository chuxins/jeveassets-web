"""P1b 单测：资产快照与历史曲线。"""
from __future__ import annotations

import json
import unittest
from datetime import timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401  注册所有表
from app.db import Base, utcnow
from app.models import AssetSnapshot, AssetSnapshotItem, Character, ItemType, Asset, User
from app.services import snapshot


def make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    return Session()


def seed_character(db, char_id: int = 1, value_hint: float = 1.0):
    user = User(display_name=f"u{char_id}")
    db.add(user)
    db.flush()
    char = Character(
        user_id=user.id,
        character_id=9000 + char_id,
        name=f"c{char_id}",
        access_token="x",
        refresh_token="y",
    )
    db.add(char)
    db.flush()
    # 两个物品：一个舰船（单价 100），一个材料（单价 1）
    db.add(ItemType(type_id=1, name="Rifter", name_zh="狂怒者级", category_name="Ship", volume=10.0, base_price=100.0))
    db.add(ItemType(type_id=2, name="Tritanium", name_zh="三钛合金", category_name="Material", volume=0.01, base_price=1.0))
    db.flush()
    db.add(
        Asset(
            character_id=char.id,
            item_id=1,
            type_id=1,
            location_id=100,
            root_location_id=100,
            quantity=2,
            depth=0,
        )
    )
    db.add(
        Asset(
            character_id=char.id,
            item_id=2,
            type_id=2,
            location_id=100,
            root_location_id=100,
            quantity=50,
            depth=0,
        )
    )
    db.commit()
    return char.id


class TestDayKey(unittest.TestCase):
    def test_normalizes_to_midnight(self) -> None:
        m = utcnow()
        key = snapshot.day_key(m)
        self.assertEqual((key.hour, key.minute, key.second, key.microsecond), (0, 0, 0, 0))
        self.assertEqual(key.date(), m.date())

    def test_idempotent(self) -> None:
        self.assertEqual(snapshot.day_key(snapshot.day_key()), snapshot.day_key())


class TestTakeSnapshot(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.cid = seed_character(self.db)

    def tearDown(self) -> None:
        self.db.close()

    def test_aggregates_value_and_categories(self) -> None:
        results = snapshot.take(self.db, [self.cid])
        self.assertEqual(len(results), 1)
        r = results[0]
        # 船 2×100 + 材料 50×1 = 250
        self.assertAlmostEqual(r.total_value, 250.0)
        self.assertEqual(r.total_items, 2)
        self.assertEqual(r.total_quantity, 52)
        self.assertTrue(r.created)
        keys = {c["key"] for c in r.by_category}
        self.assertEqual(keys, {"Ship", "Material"})
        labels = {c["key"]: c["label"] for c in r.by_category}
        self.assertEqual(labels["Ship"], "舰船")

    def test_same_day_overwrites(self) -> None:
        snapshot.take(self.db, [self.cid])
        again = snapshot.take(self.db, [self.cid])
        self.assertFalse(again[0].created)
        rows = list(self.db.scalars(select(AssetSnapshot)))
        self.assertEqual(len(rows), 1)

    def test_character_without_assets_is_skipped(self) -> None:
        user = User(display_name="empty")
        self.db.add(user)
        self.db.flush()
        char = Character(user_id=user.id, character_id=9999, name="empty")
        self.db.add(char)
        self.db.commit()
        results = snapshot.take(self.db, [char.id])
        self.assertEqual(results, [])


class TestHistory(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.cid = seed_character(self.db)
        snapshot.take(self.db, [self.cid])
        # 造一天历史
        today = snapshot.day_key()
        self.db.add(
            AssetSnapshot(
                character_id=self.cid,
                day=today - timedelta(days=1),
                mode="sell_avg",
                total_value=200.0,
                total_items=2,
                total_quantity=52,
                total_volume=1.0,
                by_category_json=json.dumps(
                    [
                        {"key": "Ship", "label": "舰船", "value": 150.0, "items": 1},
                        {"key": "Material", "label": "材料", "value": 50.0, "items": 1},
                    ],
                    ensure_ascii=False,
                ),
            )
        )
        self.db.commit()

    def tearDown(self) -> None:
        self.db.close()

    def test_points_sorted(self) -> None:
        h = snapshot.history(self.db, [self.cid], days=30)
        self.assertEqual(len(h["points"]), 2)
        days = [p["day"] for p in h["points"]]
        self.assertEqual(days, sorted(days))

    def test_change_vs_previous_day(self) -> None:
        h = snapshot.history(self.db, [self.cid], days=30)
        ch = h["change"]
        self.assertAlmostEqual(ch["current"], 250.0)
        self.assertAlmostEqual(ch["previous"], 200.0)
        self.assertAlmostEqual(ch["delta"], 50.0)
        self.assertAlmostEqual(ch["percent"], 25.0)

    def test_category_delta(self) -> None:
        rows = snapshot.category_delta(self.db, [self.cid])
        self.assertTrue(rows)
        ship = next(r for r in rows if r["key"] == "Ship")
        # 昨天 150，今天 200
        self.assertAlmostEqual(ship["delta"], 50.0)
        self.assertEqual(ship["label"], "舰船")

    def test_single_point_has_no_change(self) -> None:
        db = make_db()
        try:
            cid = seed_character(db)
            snapshot.take(db, [cid])
            h = snapshot.history(db, [cid], days=30)
            self.assertEqual(len(h["points"]), 1)
            self.assertIsNone(h["change"]["delta"])
        finally:
            db.close()

    def test_net_worth_includes_wallet(self) -> None:
        from app.models import WalletBalance

        self.db.add(WalletBalance(character_id=self.cid, balance=1000.0))
        self.db.commit()
        results = snapshot.take(self.db, [self.cid])
        r = results[0]
        self.assertAlmostEqual(r.total_value, 250.0)
        self.assertAlmostEqual(r.wallet_balance, 1000.0)
        self.assertAlmostEqual(r.net_worth, 1250.0)

        h = snapshot.history(self.db, [self.cid], days=30)
        latest = h["latest"]
        self.assertAlmostEqual(latest["wallet"], 1000.0)
        self.assertAlmostEqual(latest["net_worth"], 1250.0)
        self.assertTrue(latest["has_wallet"])

    def test_basis_degrades_when_wallet_missing(self) -> None:
        """昨天没钱包数据、今天有 → 不能按净值比，否则会凭空多出一天的量。"""
        from app.models import WalletBalance

        # setUp 已造了昨天那条（total_value=200，wallet_balance 为 NULL）
        self.db.add(WalletBalance(character_id=self.cid, balance=1000.0))
        self.db.commit()
        snapshot.take(self.db, [self.cid])

        h = snapshot.history(self.db, [self.cid], days=30)
        ch = h["change"]
        self.assertEqual(ch["basis"], "asset")
        # 按资产比：今天 250 vs 昨天 200
        self.assertAlmostEqual(ch["current"], 250.0)
        self.assertAlmostEqual(ch["delta"], 50.0)

    def test_basis_net_when_both_days_have_wallet(self) -> None:
        from app.models import WalletBalance

        self.db.add(WalletBalance(character_id=self.cid, balance=1000.0))
        self.db.commit()
        snapshot.take(self.db, [self.cid])
        # 把昨天那条也补上钱包数据
        prev = self.db.scalars(select(AssetSnapshot)).all()
        for row in prev:
            if row.wallet_balance is None:
                row.wallet_balance = 800.0
        self.db.commit()

        h = snapshot.history(self.db, [self.cid], days=30)
        ch = h["change"]
        self.assertEqual(ch["basis"], "net")
        # 今天 250+1000=1250 vs 昨天 200+800=1000
        self.assertAlmostEqual(ch["current"], 1250.0)
        self.assertAlmostEqual(ch["delta"], 250.0)


def seed_previous_day(db, cid: int, rows, total_value: float):
    """手工插一份「昨天」的快照 + 明细，用来测对比口径。

    take() 永远写今天，所以历史只能用夹具造——这也正是线上旧快照的样子：
    有汇总、没有明细（明细是后加的功能）。
    """
    yesterday = snapshot.day_key() - timedelta(days=1)
    db.add(
        AssetSnapshot(
            character_id=cid,
            day=yesterday,
            mode="sell_avg",
            total_value=total_value,
            total_items=len(rows),
            total_quantity=sum(r["quantity"] for r in rows),
            total_volume=1.0,
            by_category_json="[]",
        )
    )
    for row in rows:
        db.add(
            AssetSnapshotItem(
                character_id=cid,
                day=yesterday,
                mode="sell_avg",
                type_id=row["type_id"],
                root_location_id=row.get("root_location_id", 100),
                quantity=row["quantity"],
                value=row["value"],
            )
        )
    db.commit()
    return yesterday


class TestSnapshotItems(unittest.TestCase):
    """明细：take() 要落物品级数据，同一天重跑要整体替换。"""

    def setUp(self) -> None:
        self.db = make_db()
        self.cid = seed_character(self.db)

    def tearDown(self) -> None:
        self.db.close()

    def test_take_writes_aggregated_items(self) -> None:
        snapshot.take(self.db, [self.cid])
        rows = list(self.db.scalars(select(AssetSnapshotItem)))
        # 两件物品合成两行；同一 type_id 的零散堆叠会被合并
        self.assertEqual(len(rows), 2)
        by_type = {r.type_id: r for r in rows}
        self.assertEqual(by_type[1].quantity, 2)
        self.assertAlmostEqual(by_type[1].value, 200.0)
        self.assertEqual(by_type[2].quantity, 50)
        self.assertAlmostEqual(by_type[2].value, 50.0)
        self.assertEqual(by_type[1].root_location_id, 100)

    def test_same_day_overwrites_items(self) -> None:
        snapshot.take(self.db, [self.cid])
        snapshot.take(self.db, [self.cid])
        rows = list(self.db.scalars(select(AssetSnapshotItem)))
        self.assertEqual(len(rows), 2, "同一天重跑不该累积明细行")

    def test_items_follow_asset_changes(self) -> None:
        snapshot.take(self.db, [self.cid])
        ship = self.db.scalar(
            select(Asset).where(Asset.character_id == self.cid, Asset.type_id == 1)
        )
        ship.quantity = 3
        self.db.commit()
        snapshot.take(self.db, [self.cid])
        row = self.db.scalar(
            select(AssetSnapshotItem).where(
                AssetSnapshotItem.character_id == self.cid, AssetSnapshotItem.type_id == 1
            )
        )
        self.assertEqual(row.quantity, 3)
        self.assertAlmostEqual(row.value, 300.0)


class TestMovement(unittest.TestCase):
    """【较上次】卡片点开的明细：口径必须和卡片上的总额差一致。"""

    def setUp(self) -> None:
        self.db = make_db()
        self.cid = seed_character(self.db)
        # 今天：船 2×100 = 200，材料 50×1 = 50
        snapshot.take(self.db, [self.cid])
        # 昨天：船 1×100 = 100，材料 50×1.2 = 60
        seed_previous_day(
            self.db,
            self.cid,
            [
                {"type_id": 1, "quantity": 1, "value": 100.0},
                {"type_id": 2, "quantity": 50, "value": 60.0},
            ],
            total_value=160.0,
        )

    def tearDown(self) -> None:
        self.db.close()

    def test_rows_match_card_delta(self) -> None:
        data = snapshot.movement(self.db, [self.cid])
        history = snapshot.history(self.db, [self.cid], days=30)
        self.assertTrue(data["detail_available"])
        self.assertEqual(data["since"], history["change"]["since"])
        self.assertEqual(data["until"], history["change"]["until"])
        # 明细加总必须等于【较上次】卡片上的资产变动，否则用户只会以为算错了
        self.assertAlmostEqual(data["totals"]["delta"], history["change"]["asset_delta"])
        self.assertEqual(data["row_count"], 2)

    def test_quantity_and_price_split(self) -> None:
        data = snapshot.movement(self.db, [self.cid])
        rows = {r["type_id"]: r for r in data["rows"]}
        ship = rows[1]
        self.assertEqual(ship["kind"], "数量增加")
        self.assertAlmostEqual(ship["delta"], 100.0)
        self.assertAlmostEqual(ship["quantity_effect"], 100.0)
        self.assertAlmostEqual(ship["price_effect"], 0.0)
        material = rows[2]
        self.assertEqual(material["kind"], "仅价格变化")
        self.assertAlmostEqual(material["delta"], -10.0)
        self.assertAlmostEqual(material["quantity_effect"], 0.0)
        self.assertAlmostEqual(material["price_effect"], -10.0)
        # 两段相加等于总额差
        self.assertAlmostEqual(
            data["totals"]["quantity_effect"] + data["totals"]["price_effect"],
            data["totals"]["delta"],
        )

    def test_old_snapshots_without_detail_explain_themselves(self) -> None:
        db = make_db()
        try:
            cid = seed_character(db)
            # 只有汇总、没有明细：功能上线前的快照就长这样
            for offset in (1, 0):
                db.add(
                    AssetSnapshot(
                        character_id=cid,
                        day=snapshot.day_key() - timedelta(days=offset),
                        mode="sell_avg",
                        total_value=100.0 + offset,
                        total_items=1,
                        total_quantity=1,
                        total_volume=1.0,
                        by_category_json="[]",
                    )
                )
            db.commit()
            data = snapshot.movement(db, [cid])
            self.assertFalse(data["detail_available"])
            self.assertEqual(data["rows"], [])
            self.assertIn("明细", data["note"])
        finally:
            db.close()

    def test_single_day_has_no_comparison(self) -> None:
        db = make_db()
        try:
            cid = seed_character(db)
            snapshot.take(db, [cid])
            data = snapshot.movement(db, [cid])
            self.assertIsNone(data["since"])
            self.assertFalse(data["detail_available"])
            self.assertIn("两天", data["note"])
        finally:
            db.close()


class TestPartialDetail(unittest.TestCase):
    """只有一天有明细时必须拒绝比较，不能把缺失那天当成 0。"""

    def setUp(self) -> None:
        self.db = make_db()
        self.cid = seed_character(self.db)
        snapshot.take(self.db, [self.cid])  # 今天：有明细
        # 昨天：只有汇总，没有明细（功能上线前的样子）
        self.db.add(
            AssetSnapshot(
                character_id=self.cid,
                day=snapshot.day_key() - timedelta(days=1),
                mode="sell_avg",
                total_value=200.0,
                total_items=2,
                total_quantity=52,
                total_volume=1.0,
                by_category_json="[]",
            )
        )
        self.db.commit()

    def tearDown(self) -> None:
        self.db.close()

    def test_anchor_without_detail_refuses_comparison(self) -> None:
        data = snapshot.movement(self.db, [self.cid])
        self.assertFalse(data["detail_available"])
        self.assertEqual(data["rows"], [])
        # 提示里要点名是哪天缺明细，用户才知道该等哪天
        self.assertIn("2026", data["note"])
        self.assertIn("明细", data["note"])

    def test_current_without_detail_refuses_comparison(self) -> None:
        # 反过来：锚点有明细、当天没有（比如明细任务失败）
        self.db.query(AssetSnapshotItem).delete()
        self.db.add(
            AssetSnapshotItem(
                character_id=self.cid,
                day=snapshot.day_key() - timedelta(days=1),
                mode="sell_avg",
                type_id=1,
                root_location_id=100,
                quantity=1,
                value=100.0,
            )
        )
        self.db.commit()
        data = snapshot.movement(self.db, [self.cid])
        self.assertFalse(data["detail_available"])
        self.assertEqual(data["rows"], [])

    def test_never_reports_whole_library_as_new(self) -> None:
        """防回归：绝对不能出现「所有物品都是新增、变动等于全库价值」这种假明细。"""
        data = snapshot.movement(self.db, [self.cid])
        self.assertNotEqual(data["totals"].get("delta"), 0.0 and None)
        self.assertEqual(data["rows"], [])


class TestNoScopeLeak(unittest.TestCase):
    """设备上一个角色都看不到时，快照接口不能退化成「查全库」。"""

    def setUp(self) -> None:
        self.db = make_db()
        self.cid = seed_character(self.db)
        snapshot.take(self.db, [self.cid])

    def tearDown(self) -> None:
        self.db.close()

    def test_movement_without_visible_characters_is_empty(self) -> None:
        data = snapshot.movement(self.db, [])
        self.assertEqual(data["rows"], [])
        self.assertIsNone(data["since"])

    def test_history_without_visible_characters_is_empty(self) -> None:
        h = snapshot.history(self.db, [], days=30)
        self.assertEqual(h["points"], [])
        self.assertIsNone(h["change"]["delta"])

    def test_category_delta_without_visible_characters_is_empty(self) -> None:
        self.assertEqual(snapshot.category_delta(self.db, []), [])

    def test_none_still_means_all_characters(self) -> None:
        # 调度器/脚本走这条路径：None = 全部角色，不能被上面的守卫误伤
        self.assertTrue(snapshot.history(self.db, None, days=30)["points"])


if __name__ == "__main__":
    unittest.main()