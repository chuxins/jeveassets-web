"""去向归因：合同 / KM / 同账号转移 / 市场与流水的置信度分级。"""
from __future__ import annotations

import json
import unittest
from datetime import timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401  注册所有表
from app.db import Base, utcnow
from app.models import (
    AssetSnapshot,
    AssetSnapshotItem,
    Character,
    Contract,
    ContractItem,
    ItemType,
    KillmailLoss,
    User,
    WalletJournal,
)
from app.services.explain import explain_item
from app.services.snapshot import day_key, movement_window


def make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


SHIP = 11393
MODULE = 3041


def seed(db):
    user = User(display_name="u", settings_json="{}")
    db.add(user)
    db.flush()
    hero = Character(user_id=user.id, character_id=2124544250, name="chuxins1", device_id="d")
    alt = Character(user_id=user.id, character_id=2124544251, name="chuxins2", device_id="d")
    db.add_all([hero, alt])
    db.add_all([
        ItemType(type_id=SHIP, name="Retribution", name_zh="审判者级", category_name="Ship", base_price=3.3e7),
        ItemType(type_id=MODULE, name="Small Focused Pulse Laser I", category_name="Module", base_price=1.6e6),
    ])
    db.flush()
    today = day_key()
    yesterday = today - timedelta(days=1)
    for day, created in ((yesterday, yesterday.replace(hour=8)), (today, today.replace(hour=9))):
        db.add(AssetSnapshot(
            character_id=hero.id, day=day, mode="sell_avg", total_value=100.0,
            total_items=1, total_quantity=1, total_volume=1.0, by_category_json="[]", created_at=created,
        ))
        db.add(AssetSnapshotItem(
            character_id=hero.id, day=day, mode="sell_avg", type_id=MODULE,
            root_location_id=60003760, quantity=5 if day == yesterday else 0, value=5.0,
        ))
    db.commit()
    return hero, alt, yesterday, today


class TestExplainSignals(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.hero, self.alt, self.yesterday, self.today = seed(self.db)
        self.since = self.yesterday.replace(hour=8)
        self.until = self.today.replace(hour=9)

    def tearDown(self) -> None:
        self.db.close()

    def _kinds(self, data):
        return {signal["kind"] for signal in data["signals"]}

    def _signal(self, data, kind):
        return next(s for s in data["signals"] if s["kind"] == kind)

    def test_window_matches_snapshots(self) -> None:
        since, until = movement_window(self.db, [self.hero.id], "sell_avg")
        self.assertEqual(since, self.since)
        self.assertEqual(until, self.until)

    def test_contract_signal_is_high(self) -> None:
        db = self.db
        db.add(Contract(
            character_id=self.hero.id, contract_id=555, type="item_exchange", status="finished",
            price=8_000_000.0, issuer_id=self.hero.character_id, date_issued=self.until - timedelta(hours=3),
            date_completed=self.until - timedelta(hours=3),
        ))
        db.add(ContractItem(
            character_id=self.hero.id, contract_id=555, record_id=1,
            type_id=MODULE, quantity=3, is_included=True,
        ))
        db.commit()

        data = explain_item(db, [self.hero.id], MODULE, self.since, self.until)
        signal = self._signal(data, "contract")
        self.assertEqual(signal["confidence"], "高")
        self.assertIn("555", signal["details"][0]["text"])
        self.assertTrue(data["has_strong"])

    def test_killmail_signal_is_high(self) -> None:
        db = self.db
        db.add(KillmailLoss(
            character_id=self.hero.id, esi_character_id=self.hero.character_id,
            killmail_id=140336932, killmail_hash="h" * 40, ship_type_id=SHIP,
            killed_at=self.until - timedelta(hours=2), solar_system_id=30004722,
            total_value=37_827_931.91,
            fitted_json=json.dumps([{"type_id": MODULE, "quantity": 4, "family": "HiSlot"}]),
            url="https://zkillboard.com/kill/140336932/", fetched_at=utcnow(),
        ))
        db.commit()

        data = explain_item(db, [self.hero.id], MODULE, self.since, self.until)
        signal = self._signal(data, "killmail")
        self.assertEqual(signal["confidence"], "高")
        self.assertIn("装在这条船上的 4 件", signal["details"][0]["text"])
        self.assertTrue(signal["details"][0]["link"].endswith("/140336932/"))

        # 船本身也能命中
        data = explain_item(db, [self.hero.id], SHIP, self.since, self.until)
        self.assertIn("killmail", self._kinds(data))

    def test_transfer_signal_is_medium(self) -> None:
        db = self.db
        # 同账号另一个角色同期多了 5 件
        db.add(AssetSnapshotItem(
            character_id=self.alt.id, day=self.yesterday, mode="sell_avg",
            type_id=MODULE, root_location_id=60003760, quantity=0, value=0.0,
        ))
        db.add(AssetSnapshotItem(
            character_id=self.alt.id, day=self.today, mode="sell_avg",
            type_id=MODULE, root_location_id=60003760, quantity=5, value=5.0,
        ))
        db.commit()

        data = explain_item(db, [self.hero.id], MODULE, self.since, self.until)
        signal = self._signal(data, "transfer")
        self.assertEqual(signal["confidence"], "中")
        self.assertIn("chuxins2", signal["details"][0]["text"])
        # 只有「中」的时候不算有强证据
        self.assertFalse(data["has_strong"])

    def test_market_is_low_confidence_and_caveated(self) -> None:
        db = self.db
        db.add(WalletJournal(
            character_id=self.hero.id, entry_id=1, date=self.until - timedelta(hours=1),
            ref_type="market_transaction", amount=12_000_000.0, balance=0.0,
        ))
        db.commit()

        data = explain_item(db, [self.hero.id], MODULE, self.since, self.until)
        signal = self._signal(data, "market")
        self.assertEqual(signal["confidence"], "低")
        self.assertIn("不含物品类型", json.dumps(signal, ensure_ascii=False))
        self.assertFalse(data["has_strong"])

    def test_no_evidence_says_so(self) -> None:
        data = explain_item(self.db, [self.hero.id], 999999, self.since, self.until)
        self.assertEqual(data["signals"], [])
        self.assertFalse(data["has_strong"])
        # 「异常钱包流水」同期的保险/交易也要出现，但不能冒充原因
        self.db.add(WalletJournal(
            character_id=self.hero.id, entry_id=2, date=self.until - timedelta(minutes=30),
            ref_type="insurance", amount=1_000_000.0, balance=0.0,
        ))
        self.db.commit()
        data = explain_item(self.db, [self.hero.id], 999999, self.since, self.until)
        signal = self._signal(data, "journal")
        self.assertEqual(signal["confidence"], "低")
        self.assertFalse(data["has_strong"])


if __name__ == "__main__":
    unittest.main()
