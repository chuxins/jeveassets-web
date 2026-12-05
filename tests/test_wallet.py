"""P1b 单测：钱包余额与挂单概况。"""
from __future__ import annotations

import unittest
from datetime import timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.db import Base, utcnow
from app.models import Character, MarketOrder, User, WalletBalance, WalletJournal
from app.services.esi.getters.wallet import (
    JournalGetter,
    MarketOrdersGetter,
    WalletGetter,
    journal_stats,
    orders_summary,
)


def make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


def seed_character(db, char_id: int = 1) -> tuple[int, Character]:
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
    db.commit()
    return char.id, char


class TestWalletGetter(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.cid, self.char = seed_character(self.db)

    def tearDown(self) -> None:
        self.db.close()

    def test_persist_creates_then_updates(self) -> None:
        g = WalletGetter()
        g.persist(self.db, self.char, [{"character_id": self.cid, "balance": 1000.0}])
        self.db.commit()
        self.assertAlmostEqual(self.db.get(WalletBalance, self.cid).balance, 1000.0)

        g.persist(self.db, self.char, [{"character_id": self.cid, "balance": 2500.5}])
        self.db.commit()
        self.assertAlmostEqual(self.db.get(WalletBalance, self.cid).balance, 2500.5)


class TestOrders(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.cid, self.char = seed_character(self.db)

    def tearDown(self) -> None:
        self.db.close()

    def _order(self, order_id: int, **kw):
        base = dict(
            character_id=self.cid,
            order_id=order_id,
            type_id=34,
            location_id=60014945,
            price=100.0,
            volume_total=100,
            volume_remain=100,
            is_buy_order=False,
            issued=utcnow(),
            duration=30,
            min_volume=1,
            order_range="station",
            escrow=0.0,
        )
        base.update(kw)
        return MarketOrder(**base)

    def test_summary_splits_buy_and_sell(self) -> None:
        self.db.add(self._order(1, price=10.0, volume_remain=100, is_buy_order=False))
        self.db.add(
            self._order(2, price=20.0, volume_remain=50, is_buy_order=True, escrow=1000.0)
        )
        self.db.commit()
        s = orders_summary(self.db, [self.cid])
        self.assertEqual(s["count"], 2)
        self.assertEqual(s["sell"]["count"], 1)
        self.assertAlmostEqual(s["sell"]["value"], 1000.0)  # 10 × 100
        self.assertAlmostEqual(s["sell"]["volume"], 100)
        self.assertEqual(s["buy"]["count"], 1)
        self.assertAlmostEqual(s["buy"]["value"], 1000.0)  # 20 × 50
        self.assertAlmostEqual(s["buy"]["escrow"], 1000.0)

    def test_expiring_orders_listed(self) -> None:
        soon = utcnow() - timedelta(days=29)  # 30 天期，明天到期
        self.db.add(self._order(3, issued=soon, duration=30))
        self.db.commit()
        s = orders_summary(self.db, [self.cid])
        self.assertEqual(len(s["expiring"]), 1)
        self.assertLessEqual(s["expiring"][0]["days_left"], 2)

    def test_fresh_order_not_expiring(self) -> None:
        self.db.add(self._order(4, issued=utcnow(), duration=90))
        self.db.commit()
        self.assertEqual(orders_summary(self.db, [self.cid])["expiring"], [])

    def test_empty_character_ids(self) -> None:
        s = orders_summary(self.db, [])
        self.assertEqual(s["count"], 0)

    def test_persist_replaces_stale_orders(self) -> None:
        g = MarketOrdersGetter()
        rows = [
            {
                "character_id": self.cid,
                "order_id": 10,
                "type_id": 34,
                "location_id": 60014945,
                "region_id": 10000002,
                "price": 5.0,
                "volume_total": 10,
                "volume_remain": 10,
                "is_buy_order": False,
                "issued": utcnow(),
                "duration": 30,
                "min_volume": 1,
                "order_range": "station",
                "escrow": 0.0,
            }
        ]
        g.persist(self.db, self.char, list(rows))
        self.assertEqual(len(list(self.db.query(MarketOrder).all())), 1)
        # 下一轮只剩另一个订单，旧的应被清掉
        rows[0]["order_id"] = 11
        g.persist(self.db, self.char, list(rows))
        remaining = [o.order_id for o in self.db.query(MarketOrder).all()]
        self.assertEqual(remaining, [11])


class TestJournal(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.cid, self.char = seed_character(self.db)

    def tearDown(self) -> None:
        self.db.close()

    def _entry(self, entry_id: int, amount: float, ref: str, days_ago: float = 1):
        return WalletJournal(
            character_id=self.cid,
            entry_id=entry_id,
            date=utcnow() - timedelta(days=days_ago),
            ref_type=ref,
            amount=amount,
            balance=1000.0,
            description="x",
            tax=0.0,
        )

    def test_stats_income_expense_net(self) -> None:
        self.db.add_all(
            [
                self._entry(1, 500.0, "market_transaction"),
                self._entry(2, -200.0, "broker_fee"),
                self._entry(3, 300.0, "contract_price_payment"),
            ]
        )
        self.db.commit()
        s = journal_stats(self.db, [self.cid], days=30)
        self.assertAlmostEqual(s["income"], 800.0)
        self.assertAlmostEqual(s["expense"], -200.0)
        self.assertAlmostEqual(s["net"], 600.0)
        self.assertEqual(s["count"], 3)
        self.assertEqual(len(s["by_type"]), 3)
        # 中文标签来自 REF_TYPE_ZH
        labels = {t["ref_type"]: t["label"] for t in s["by_type"]}
        self.assertEqual(labels["market_transaction"], "市场交易")
        self.assertEqual(labels["broker_fee"], "中介费")

    def test_old_entries_excluded_by_window(self) -> None:
        self.db.add(self._entry(4, 100.0, "market_transaction", days_ago=60))
        self.db.commit()
        self.assertEqual(journal_stats(self.db, [self.cid], days=30)["count"], 0)
        self.assertEqual(journal_stats(self.db, [self.cid], days=90)["count"], 1)

    def test_convert_drops_entries_beyond_keep_window(self) -> None:
        g = JournalGetter()
        payload = [
            {"id": 1, "date": (utcnow() - timedelta(days=5)).isoformat() + "Z", "ref_type": "market_transaction", "amount": 10},
            {"id": 2, "date": (utcnow() - timedelta(days=200)).isoformat() + "Z", "ref_type": "market_transaction", "amount": 20},
            {"id": 3, "date": "bad-date", "ref_type": "x", "amount": 30},
        ]
        rows = g.convert(payload, self.char)
        self.assertEqual([r["entry_id"] for r in rows], [1])

    def test_persist_is_idempotent(self) -> None:
        g = JournalGetter()
        rows = g.convert(
            [{"id": 7, "date": utcnow().isoformat() + "Z", "ref_type": "market_transaction", "amount": 5}],
            self.char,
        )
        g.persist(self.db, self.char, list(rows))
        g.persist(self.db, self.char, list(rows))
        self.assertEqual(self.db.query(WalletJournal).count(), 1)

    def test_empty_character_ids(self) -> None:
        s = journal_stats(self.db, [], days=30)
        self.assertEqual(s["count"], 0)
        self.assertEqual(s["net"], 0.0)

    def test_exclude_transfers_filters_internal(self) -> None:
        self.db.add_all(
            [
                self._entry(10, 1000.0, "player_donation"),  # 内部：小号搬钱
                self._entry(11, 500.0, "corporation_account_withdrawal"),  # 内部
                self._entry(12, 300.0, "bounty_prizes"),  # 真实收益
                self._entry(13, -100.0, "brokers_fee"),  # 真实支出
            ]
        )
        self.db.commit()

        # 显式关掉才能看到原始口径（含内部腾挪）
        raw = journal_stats(self.db, [self.cid], days=30, exclude_transfers=False)
        self.assertAlmostEqual(raw["income"], 1800.0)
        self.assertEqual(raw["count"], 4)
        self.assertEqual(raw["excluded_types"], [])

        # 默认就剔除内部转账：不再需要传参
        real = journal_stats(self.db, [self.cid], days=30)
        self.assertAlmostEqual(real["income"], 300.0)
        self.assertAlmostEqual(real["expense"], -100.0)
        self.assertAlmostEqual(real["net"], 200.0)
        self.assertEqual(real["count"], 2)
        self.assertIn("player_donation", real["excluded_types"])
        types = {t["ref_type"] for t in real["by_type"]}
        self.assertEqual(types, {"bounty_prizes", "brokers_fee"})

    def test_empty_character_ids_with_exclude(self) -> None:
        s = journal_stats(self.db, [], days=30, exclude_transfers=True)
        self.assertEqual(s["count"], 0)
        self.assertTrue(s["excluded_types"])


if __name__ == "__main__":
    unittest.main()