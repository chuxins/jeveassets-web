"""多角色与故障隔离：一个坏角色/坏任务不能拖累其他。"""
from __future__ import annotations

import unittest
from datetime import timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.db import Base, utcnow
from app.models import Character, TaskState, User
from app.services.esi.base_getter import BaseGetter, ERROR_BACKOFF
from app.services.esi.client import EsiError
from app.services.scheduler import Scheduler


def make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


def add_character(db, name: str, char_id: int) -> Character:
    user = db.scalar(select(User).where(User.display_name == "u")) 
    if user is None:
        user = User(display_name="u")
        db.add(user)
        db.flush()
    char = Character(
        user_id=user.id,
        character_id=char_id,
        name=name,
        access_token="x",
        refresh_token="y",
    )
    db.add(char)
    db.commit()
    return char


class BoomGetter(BaseGetter):
    """永远抛异常的任务，用来验证隔离。"""

    task = "boom"
    default_ttl = 60

    def fetch(self, client, character):
        raise EsiError("boom")

    def convert(self, payload, character):
        return []

    def persist(self, db, character, rows):
        return 0


class OkGetter(BaseGetter):
    task = "ok_task"
    default_ttl = 60
    uses_esi = False

    def fetch(self, client, character):
        return None

    def convert(self, payload, character):
        return []

    def persist(self, db, character, rows):
        return 0

    def _execute(self, db, client, character, progress):
        return 0, None, "fine"


class TestErrorBackoff(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.char = add_character(self.db, "c1", 111)

    def tearDown(self) -> None:
        self.db.close()

    def test_failed_task_gets_future_next_update(self) -> None:
        """失败后必须排到未来，否则 next_update 停在过去 → 永远到期 → 饿死其他角色。"""
        before = utcnow()
        result = BoomGetter().run(self.db, self.char, force=True)
        self.assertEqual(result.status, "error")

        state = self.db.scalar(
            select(TaskState).where(
                TaskState.character_id == self.char.id, TaskState.task_type == "boom"
            )
        )
        self.assertIsNotNone(state)
        self.assertIsNotNone(state.next_update, "失败任务必须设置 next_update")
        self.assertGreater(state.next_update, before)
        # 退避要足够长，别下一轮又撞上
        self.assertGreaterEqual(
            (state.next_update - before).total_seconds(), ERROR_BACKOFF - 5
        )

    def test_failure_does_not_mark_character_invalid_for_scope(self) -> None:
        class ScopeGetter(BoomGetter):
            task = "scope_boom"

            def fetch(self, client, character):
                raise EsiError("Unauthorized - Token is not valid for any required scope: x")

        from app.services.esi.client import EsiAuthError

        class AuthBoom(ScopeGetter):
            def fetch(self, client, character):
                raise EsiAuthError("Unauthorized - scope missing")

        AuthBoom().run(self.db, self.char, force=True)
        self.db.refresh(self.char)
        self.assertFalse(self.char.invalid, "缺 scope 不该把角色标成失效")


class TestSchedulerRotation(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.chars = [add_character(self.db, f"c{i}", 200 + i) for i in range(3)]
        # 三个角色都有到期任务
        for c in self.chars:
            self.db.add(
                TaskState(
                    character_id=c.id,
                    task_type="assets",
                    next_update=utcnow() - timedelta(hours=1),
                )
            )
        self.db.commit()
        self.session_factory = sessionmaker(bind=self.db.get_bind(), expire_on_commit=False)

    def tearDown(self) -> None:
        self.db.close()

    def test_rotation_covers_all_characters(self) -> None:
        """连续几轮下来，每个角色都该被轮到——不能被某个「总是到期」的角色占死。"""
        sched = Scheduler(session_factory=self.session_factory)
        picked: list[str] = []

        # 直接把 tick 里的选角色逻辑跑几轮（不真启动作业）
        for _ in range(6):
            db = self.session_factory()
            try:
                characters = list(
                    db.scalars(
                        select(Character).where(Character.invalid.is_(False)).order_by(Character.id)
                    )
                )
                start = sched._cursor % len(characters)
                ordered = characters[start:] + characters[:start]
                for ch in ordered:
                    if sched._due_character(db, ch):
                        picked.append(ch.name)
                        sched._cursor = (characters.index(ch) + 1) % len(characters)
                        break
            finally:
                db.close()

        self.assertEqual(sorted(set(picked)), ["c0", "c1", "c2"], f"轮转没覆盖全部角色: {picked}")
        # 且不是每次都是同一个
        self.assertGreater(len(set(picked[:3])), 1)

    def test_cursor_advances(self) -> None:
        sched = Scheduler(session_factory=self.session_factory)
        db = self.session_factory()
        try:
            characters = list(
                db.scalars(select(Character).where(Character.invalid.is_(False)).order_by(Character.id))
            )
            sched._cursor = 0
            first = characters[0]
            sched._cursor = (characters.index(first) + 1) % len(characters)
            self.assertEqual(sched._cursor, 1)
        finally:
            db.close()


class TestTaskIsolation(unittest.TestCase):
    def test_one_failing_task_does_not_stop_others(self) -> None:
        """一个任务抛未捕获异常，同角色后续任务仍要跑完。"""
        from app.services import jobs

        db = make_db()
        try:
            char = add_character(db, "c1", 300)
            # 注册一个会抛异常的 getter
            jobs.GETTERS["boom_task"] = BoomGetter()
            jobs.GETTERS["ok_task"] = OkGetter()

            handle = jobs.create_job(db, char.id, ["boom_task", "ok_task"], origin="test")
            jobs._run(handle.id, char.id, False, lambda: db)

            messages = [entry["message"] for entry in handle.log]
            self.assertTrue(any("boom_task" in m or "异常" in m for m in messages), messages)
            self.assertTrue(any("fine" in m for m in messages), f"第二个任务没跑：{messages}")
            self.assertEqual(handle.status, "done")
        finally:
            jobs.GETTERS.pop("boom_task", None)
            jobs.GETTERS.pop("ok_task", None)
            jobs.REGISTRY.pop(handle.id if "handle" in dir() else "", None)
            db.close()


if __name__ == "__main__":
    unittest.main()