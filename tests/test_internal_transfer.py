"""「排除内部转账」必须按对手方判断，不能按类型一刀切。

`player_donation` 既可能是自己两个号之间倒钱，也可能是朋友转给你的。
按类型全砍会把真实收入也算没。
"""
from __future__ import annotations

import unittest
from datetime import timedelta

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.db import Base, utcnow
from app.models import Character, User, WalletJournal
from app.services.esi.getters.wallet import INTERNAL_TRANSFER_TYPES, journal_stats


def make_db():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record):  # noqa: ANN001
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


ESI_A = 1001
ESI_B = 1002
ESI_OUTSIDER = 9999


class TestInternalTransferFilter(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.user = User(display_name="op")
        self.db.add(self.user)
        self.db.commit()

        self.char_a = Character(
            user_id=self.user.id, character_id=ESI_A, name="a", device_id="dev1"
        )
        self.char_b = Character(
            user_id=self.user.id, character_id=ESI_B, name="b", device_id="dev1"
        )
        self.db.add_all([self.char_a, self.char_b])
        self.db.commit()

        self.own = {self.char_a.id: ESI_A, self.char_b.id: ESI_B}
        self._entry = 0

    def tearDown(self) -> None:
        self.db.close()

    def add(
        self,
        char: Character,
        amount: float,
        other: int,
        ref_type: str = "player_donation",
        me_is_first: bool = True,
    ) -> None:
        self._entry += 1
        first = char.character_id if me_is_first else other
        second = other if me_is_first else char.character_id
        self.db.add(
            WalletJournal(
                character_id=char.id,
                entry_id=self._entry,
                date=utcnow(),
                ref_type=ref_type,
                amount=amount,
                balance=0.0,
                first_party_id=first,
                second_party_id=second,
            )
        )
        self.db.commit()

    def stats(self, exclude: bool = True) -> dict:
        ids = [self.char_a.id, self.char_b.id]
        return journal_stats(self.db, ids, days=30, exclude_transfers=exclude, own_esi_ids=self.own)

    # ---- 核心场景 ----

    def test_transfer_between_own_chars_is_excluded(self) -> None:
        """自己两个号之间倒钱 → 内部，剔除。"""
        self.add(self.char_a, -1_000_000, ESI_B)
        s = self.stats()
        self.assertEqual(s["count"], 0)
        self.assertEqual(s["excluded_count"], 1)

    def test_transfer_to_outsider_is_kept(self) -> None:
        """给陌生人转钱 → 外部支出，保留。"""
        self.add(self.char_a, -500_000, ESI_OUTSIDER)
        s = self.stats()
        self.assertEqual(s["count"], 1)
        self.assertEqual(s["expense"], -500_000)
        self.assertEqual(s["excluded_count"], 0)

    def test_transfer_from_outsider_is_kept(self) -> None:
        """朋友转给你 → 外部收入，保留。"""
        self.add(self.char_a, 800_000, ESI_OUTSIDER, me_is_first=False)
        s = self.stats()
        self.assertEqual(s["count"], 1)
        self.assertEqual(s["income"], 800_000)

    def test_party_order_does_not_matter(self) -> None:
        """我方在 first 还是 second 无所谓，判断的是「对方是不是自己人」。"""
        self.add(self.char_a, -100, ESI_B, me_is_first=True)
        self.add(self.char_a, -200, ESI_B, me_is_first=False)
        s = self.stats()
        self.assertEqual(s["excluded_count"], 2)
        self.assertEqual(s["count"], 0)

    def test_non_transfer_type_always_kept(self) -> None:
        """市场交易、合同收款这类根本不是转账，跟对手方无关。"""
        self.add(self.char_a, 1_000, ESI_B, ref_type="market_transaction")
        s = self.stats()
        self.assertEqual(s["count"], 1)
        self.assertEqual(s["excluded_count"], 0)

    def test_mixed_batch(self) -> None:
        self.add(self.char_a, -1_000_000, ESI_B)  # 内部，剔
        self.add(self.char_a, -300_000, ESI_OUTSIDER)  # 外部，留
        self.add(self.char_a, 2_000_000, ESI_OUTSIDER, me_is_first=False)  # 外部，留
        self.add(self.char_b, -50_000, ESI_A)  # 内部，剔
        s = self.stats()
        self.assertEqual(s["count"], 2)
        self.assertEqual(s["excluded_count"], 2)
        self.assertEqual(s["income"], 2_000_000)
        self.assertEqual(s["expense"], -300_000)

    def test_exclude_off_keeps_everything(self) -> None:
        self.add(self.char_a, -1_000_000, ESI_B)
        self.add(self.char_a, -300_000, ESI_OUTSIDER)
        s = self.stats(exclude=False)
        self.assertEqual(s["count"], 2)
        self.assertEqual(s["excluded_count"], 0)

    # ---- 设备边界 ----

    def test_char_from_other_device_not_treated_as_self(self) -> None:
        """别的设备上的角色不算「自己人」——那台设备的账本里看不到它。"""
        # 只把 A 当作本设备可见；B 虽然同 user，但不在 own_esi_ids 里
        self.add(self.char_a, -1_000_000, ESI_B)
        s = journal_stats(
            self.db,
            [self.char_a.id],
            days=30,
            exclude_transfers=True,
            own_esi_ids={self.char_a.id: ESI_A},
        )
        # 对手方 B 不在本设备可见集合里 → 当成外部转账，保留
        self.assertEqual(s["count"], 1)
        self.assertEqual(s["excluded_count"], 0)

    def test_fallback_without_own_ids(self) -> None:
        """老调用没给 own_esi_ids 时退回按类型全砍，不能崩。"""
        self.add(self.char_a, -1_000_000, ESI_OUTSIDER)
        s = journal_stats(
            self.db, [self.char_a.id], days=30, exclude_transfers=True, own_esi_ids=None
        )
        self.assertEqual(s["count"], 0)  # 老行为：按类型剔除

    def test_unknown_counterparty_kept(self) -> None:
        """data 异常（两边都对不上自己）时保守保留，别把流水吞掉。"""
        self._entry += 1
        self.db.add(
            WalletJournal(
                character_id=self.char_a.id,
                entry_id=self._entry,
                date=utcnow(),
                ref_type="player_donation",
                amount=-1234,
                balance=0.0,
                first_party_id=ESI_OUTSIDER,
                second_party_id=ESI_OUTSIDER + 1,
            )
        )
        self.db.commit()
        s = self.stats()
        self.assertEqual(s["count"], 1)

    def test_transfer_types_are_what_we_think(self) -> None:
        self.assertIn("player_donation", INTERNAL_TRANSFER_TYPES)
        self.assertNotIn("market_transaction", INTERNAL_TRANSFER_TYPES)


class TestJournalRoute(unittest.TestCase):
    """`/api/wallet/journal` 始终剔除内部转账，但朋友转赠必须留着。"""

    def setUp(self) -> None:
        from app.models import User, WalletJournal

        self.db = make_db()
        self.user = User(display_name="u", settings_json="{}")
        self.db.add(self.user)
        self.db.flush()
        self.a = Character(user_id=self.user.id, character_id=1001, name="A", device_id="dev")
        self.b = Character(user_id=self.user.id, character_id=1002, name="B", device_id="dev")
        self.db.add_all([self.a, self.b])
        self.db.flush()
        self.user._device_id = "dev"

        def entry(entry_id, ref_type, amount, first, second):
            return WalletJournal(
                character_id=self.a.id, entry_id=entry_id, date=utcnow(),
                ref_type=ref_type, amount=amount, balance=0.0,
                first_party_id=first, second_party_id=second,
            )

        self.db.add_all([
            # 自己两个号之间倒钱 → 剔除
            entry(1, "player_donation", 1000.0, self.a.character_id, self.b.character_id),
            # 朋友转赠 → 保留（ref_type 相同，但对手方不是自己人）
            entry(2, "player_donation", 500.0, 9999, self.a.character_id),
            # 普通收入 → 保留
            entry(3, "bounty_prizes", 300.0, None, self.a.character_id),
        ])
        self.db.commit()

    def tearDown(self) -> None:
        self.db.close()

    def test_journal_excludes_internal_but_keeps_friend(self) -> None:
        from app.api.routes import wallet as wallet_routes

        result = wallet_routes.journal(
            character_id=None, days=30, page=1, page_size=50, user=self.user, db=self.db
        )
        rows = result["data"]
        self.assertEqual(len(rows), 2, rows)
        self.assertEqual({r["ref_type"] for r in rows}, {"player_donation", "bounty_prizes"})
        # 留下的是「朋友转赠」那笔，不是 A→B 的内部转账
        donation = next(r for r in rows if r["ref_type"] == "player_donation")
        self.assertAlmostEqual(donation["amount"], 500.0)
        self.assertEqual(result["excluded_internal"], 1)
        self.assertEqual(result["stats"]["excluded_count"], 1)
        self.assertAlmostEqual(result["stats"]["income"], 800.0)


if __name__ == "__main__":
    unittest.main()