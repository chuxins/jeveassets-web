"""快照归属：按邮箱账号保留，而不是按 characters 那一行。

规则（对应需求）：
- 角色删掉再加回**同一个邮箱** → 历史曲线接着画；
- 角色被加到**另一个邮箱** → 旧快照删除，新账号从零开始。
"""
from __future__ import annotations

import unittest
from datetime import timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.db import Base
from app.models import Asset, AssetSnapshot, AssetSnapshotItem, Character, ItemType, User
from app.services import snapshot


def make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


def seed(db, email: str, esi_id: int, item_id: int) -> Character:
    user = User(email=email, display_name=email.split("@")[0])
    db.add(user)
    db.flush()
    character = Character(user_id=user.id, character_id=esi_id, name=f"c{esi_id}", access_token="x", refresh_token="y")
    db.add(character)
    db.flush()
    if db.get(ItemType, 1) is None:  # 多账号时不要重复插同一个 type
        db.add(ItemType(type_id=1, name="Rifter", category_name="Ship", volume=10.0, base_price=100.0))
    db.flush()
    db.add(
        Asset(
            character_id=character.id,
            item_id=item_id,
            type_id=1,
            location_id=100,
            root_location_id=100,
            quantity=2,
            depth=0,
        )
    )
    db.commit()
    return character


class TestSnapshotOwnership(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()

    def tearDown(self) -> None:
        self.db.close()

    def test_take_records_account_and_esi_id(self) -> None:
        character = seed(self.db, "a@example.com", 9001, 1)
        snapshot.take(self.db, [character.id])

        row = self.db.scalar(select(AssetSnapshot))
        self.assertEqual(row.user_id, character.user_id)
        self.assertEqual(row.esi_character_id, 9001)
        self.assertEqual(row.character_id, character.id)

        item = self.db.scalar(select(AssetSnapshotItem))
        self.assertEqual(item.user_id, character.user_id)
        self.assertEqual(item.esi_character_id, 9001)

    def test_delete_character_keeps_snapshot_but_detaches_it(self) -> None:
        character = seed(self.db, "a@example.com", 9001, 1)
        snapshot.take(self.db, [character.id])
        owner_id = character.user_id

        detached = snapshot.detach_character(self.db, character)
        self.assertGreater(detached, 0)
        self.db.delete(character)
        self.db.commit()

        row = self.db.scalar(select(AssetSnapshot))
        self.assertIsNotNone(row, "删除角色后快照不该消失")
        self.assertIsNone(row.character_id, "快照应解绑，等同一个号回来再绑")
        self.assertEqual(row.user_id, owner_id)
        self.assertEqual(row.esi_character_id, 9001)
        self.assertEqual(self.db.scalar(select(AssetSnapshotItem)).character_id, None)

    def test_readd_same_character_same_account_rebinds_history(self) -> None:
        character = seed(self.db, "a@example.com", 9001, 1)
        snapshot.take(self.db, [character.id])
        # 把这条快照挪到「昨天」，当作真实历史点
        history_row = self.db.scalar(select(AssetSnapshot))
        history_row.day = snapshot.day_key() - timedelta(days=1)
        self.db.commit()
        old_day_count = len(self.db.scalars(select(AssetSnapshot)).all())

        snapshot.detach_character(self.db, character)
        user = self.db.get(User, character.user_id)
        self.db.delete(character)
        self.db.commit()

        # 同一个邮箱重新授权同一个 EVE 号：characters 主键变了，EVE ID 没变
        again = Character(user_id=user.id, character_id=9001, name="c9001", access_token="x", refresh_token="y")
        self.db.add(again)
        self.db.commit()
        self.db.add(
            Asset(
                character_id=again.id,
                item_id=2,
                type_id=1,
                location_id=100,
                root_location_id=100,
                quantity=2,
                depth=0,
            )
        )
        self.db.commit()

        rebound = snapshot.rebind_character(self.db, again)
        self.assertEqual(rebound, 2, "汇总 + 明细各回绑一条")

        rows = list(self.db.scalars(select(AssetSnapshot)))
        self.assertEqual(len(rows), old_day_count)
        self.assertTrue(all(r.character_id == again.id for r in rows), "历史快照应绑回新角色行")

        # 曲线能接着画：今天再记一条，历史点还在
        snapshot.take(self.db, [again.id])
        points = snapshot.history(self.db, [again.id], days=30)["points"]
        self.assertEqual(len(points), 2, "同一天覆盖，加上历史那天应该有两个点")

    def test_move_to_another_account_drops_old_snapshots(self) -> None:
        character = seed(self.db, "a@example.com", 9001, 1)
        snapshot.take(self.db, [character.id])
        old_user_id = character.user_id

        dropped = snapshot.drop_for_account(self.db, old_user_id, 9001)
        self.db.commit()
        self.assertGreater(dropped, 0)
        self.assertEqual(self.db.scalar(select(AssetSnapshot)), None, "换邮箱后旧快照应被清空")
        self.assertEqual(self.db.scalar(select(AssetSnapshotItem)), None)

    def test_drop_only_touches_target_account(self) -> None:
        a = seed(self.db, "a@example.com", 9001, 1)
        b = seed(self.db, "b@example.com", 9002, 2)
        snapshot.take(self.db, [a.id, b.id])

        snapshot.drop_for_account(self.db, a.user_id, 9001)
        self.db.commit()

        remaining = list(self.db.scalars(select(AssetSnapshot)))
        self.assertEqual(len(remaining), 1, "只删目标账号的那条")
        self.assertEqual(remaining[0].user_id, b.user_id)
        self.assertEqual(remaining[0].esi_character_id, 9002)


if __name__ == "__main__":
    unittest.main()
