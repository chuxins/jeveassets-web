"""技能中文化：类型中文名补齐 + 新技能自动排期。

`type_names` 是 24 小时 TTL，`skills` 是 1 小时。没有排期逻辑的话，新学的技能书
会在面板上挂一整天英文名（`Cruise Missiles`），这里盯的就是这条。
"""
from __future__ import annotations

import unittest
from datetime import timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.db import Base, utcnow
from app.models import GlobalTaskState, ItemType
from app.services.esi.getters.type_names import TypeNamesGetter, schedule_backfill


def make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


class TestScheduleBackfill(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        # 一个已经中文齐全的技能书，一个缺中文名的技能书
        self.db.add_all(
            [
                ItemType(type_id=3300, name="Gunnery", name_zh="射击学", group_id=255, group_name_zh="射击学"),
                ItemType(type_id=3326, name="Cruise Missiles", name_zh=None, group_id=None),
            ]
        )
        self.db.commit()

    def tearDown(self) -> None:
        self.db.close()

    def test_missing_skill_schedules_type_names(self) -> None:
        self.assertTrue(schedule_backfill(self.db, {3326}))
        state = self.db.get(GlobalTaskState, TypeNamesGetter.task)
        self.assertIsNotNone(state, "应该建出全局 type_names 状态")
        self.assertLessEqual(state.next_update, utcnow() + timedelta(seconds=1))

    def test_complete_skill_does_not_schedule(self) -> None:
        self.assertFalse(schedule_backfill(self.db, {3300}))
        self.assertIsNone(self.db.get(GlobalTaskState, TypeNamesGetter.task))

    def test_empty_input_is_noop(self) -> None:
        self.assertFalse(schedule_backfill(self.db, set()))
        self.assertFalse(schedule_backfill(self.db, None))

    def test_rerun_updates_existing_state(self) -> None:
        self.db.add(
            GlobalTaskState(
                task_type=TypeNamesGetter.task,
                next_update=utcnow() + timedelta(hours=20),
                status="ok",
            )
        )
        self.db.commit()
        self.assertTrue(schedule_backfill(self.db, {3326}))
        state = self.db.get(GlobalTaskState, TypeNamesGetter.task)
        self.assertLessEqual(state.next_update, utcnow() + timedelta(seconds=1))
        self.assertEqual(state.status, "idle", "要让调度器认为它该重跑")


if __name__ == "__main__":
    unittest.main()
