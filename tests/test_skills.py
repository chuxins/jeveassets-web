"""技能与跨角色对比。

技能点、分组统计、队列时长这几处算法如果错了，用户看不出问题但数字全歪，
所以都要有断言。
"""
from __future__ import annotations

import unittest
from datetime import timedelta

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.db import Base, utcnow
from app.models import (
    Character,
    CharacterSkill,
    ItemType,
    SkillQueueItem,
    User,
)
from app.services.esi.getters.skills import SkillQueueGetter, SkillsGetter, skills_summary


def make_db():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record):  # noqa: ANN001
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


class TestSkillsSummary(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.user = User(display_name="op")
        self.db.add(self.user)
        self.db.commit()
        self.char = Character(user_id=self.user.id, character_id=1001, name="a", device_id="d1")
        self.db.add(self.char)
        self.db.commit()

        # 三个技能分两组
        for skill_id, group_id, gname, sp, lvl in (
            (3300, 257, "导航学", 256000, 5),
            (3319, 1218, "工程学", 80000, 5),
            (3413, 1218, "工程学", 40000, 3),
        ):
            self.db.add(
                ItemType(
                    type_id=skill_id,
                    name=f"skill {skill_id}",
                    name_zh=f"技能 {skill_id}",
                    group_id=group_id,
                    group_name=gname,
                    group_name_zh=gname,
                )
            )
            self.db.add(
                CharacterSkill(
                    character_id=self.char.id,
                    skill_id=skill_id,
                    active_level=lvl,
                    trained_level=lvl,
                    skillpoints=sp,
                )
            )
        self.db.commit()

    def tearDown(self) -> None:
        self.db.close()

    def test_total_and_count(self) -> None:
        s = skills_summary(self.db, [self.char.id])
        self.assertEqual(s["total_sp"], 376000)
        self.assertEqual(s["skill_count"], 3)

    def test_group_aggregation_sorted_by_sp(self) -> None:
        s = skills_summary(self.db, [self.char.id])
        groups = [g["group"] for g in s["by_group"]]
        self.assertEqual(groups, ["导航学", "工程学"])  # 256000 > 120000
        eng = next(g for g in s["by_group"] if g["group"] == "工程学")
        self.assertEqual(eng["skills"], 2)
        self.assertEqual(eng["sp"], 120000)

    def test_empty_characters(self) -> None:
        s = skills_summary(self.db, [])
        self.assertEqual(s["total_sp"], 0)
        self.assertEqual(s["queue_seconds"], 0)

    def test_queue_duration_uses_latest_finish(self) -> None:
        now = utcnow()
        self.db.add_all(
            [
                SkillQueueItem(
                    character_id=self.char.id,
                    queue_position=0,
                    skill_id=3300,
                    finished_level=5,
                    finish_date=now + timedelta(hours=5),
                ),
                SkillQueueItem(
                    character_id=self.char.id,
                    queue_position=1,
                    skill_id=3319,
                    finished_level=4,
                    finish_date=now + timedelta(days=2),
                ),
            ]
        )
        self.db.commit()
        s = skills_summary(self.db, [self.char.id])
        self.assertEqual(len(s["queue"]), 2)
        # 剩余时长按最后一个完成时间算，约 2 天
        self.assertGreater(s["queue_seconds"], 86400 * 1.9)
        self.assertLess(s["queue_seconds"], 86400 * 2.1)

    def test_empty_queue_is_zero(self) -> None:
        s = skills_summary(self.db, [self.char.id])
        self.assertEqual(s["queue_seconds"], 0)
        self.assertIsNone(s["queue_finish"])


class TestSkillsGetter(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.user = User(display_name="op")
        self.db.add(self.user)
        self.db.commit()
        self.char = Character(user_id=self.user.id, character_id=1001, name="a")
        self.db.add(self.char)
        self.db.commit()

    def tearDown(self) -> None:
        self.db.close()

    def test_convert_payload(self) -> None:
        payload = {
            "total_sp": 999,
            "skills": [
                {"skill_id": 3300, "active_skill_level": 5, "trained_skill_level": 5, "skillpoints_in_skill": 256000},
                {"skill_id": 3319, "active_skill_level": 3, "trained_skill_level": 5, "skillpoints_in_skill": 80000},
            ],
        }
        rows = SkillsGetter().convert(payload, self.char)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["active_level"], 3)
        self.assertEqual(rows[1]["trained_level"], 5)  # 被剥离，两者不同
        self.assertEqual(rows[0]["skillpoints"], 256000)

    def test_convert_skips_bad_rows(self) -> None:
        payload = {"skills": [{"skill_id": 1}, "garbage", {"no_id": 1}]}
        rows = SkillsGetter().convert(payload, self.char)
        self.assertEqual(len(rows), 1)

    def test_persist_replaces_stale(self) -> None:
        """技能不会凭空消失，但重制/退款会——本次没返回的应该被删掉。"""
        g = SkillsGetter()
        g.persist(self.db, self.char, g.convert({"skills": [
            {"skill_id": 1, "trained_skill_level": 5, "skillpoints_in_skill": 100},
            {"skill_id": 2, "trained_skill_level": 3, "skillpoints_in_skill": 50},
        ]}, self.char))
        self.assertEqual(skills_summary(self.db, [self.char.id])["skill_count"], 2)

        g.persist(self.db, self.char, g.convert({"skills": [
            {"skill_id": 1, "trained_skill_level": 5, "skillpoints_in_skill": 100},
        ]}, self.char))
        self.assertEqual(skills_summary(self.db, [self.char.id])["skill_count"], 1)

    def test_queue_persist_is_whole_replace(self) -> None:
        q = SkillQueueGetter()
        q.persist(self.db, self.char, q.convert([
            {"skill_id": 1, "queue_position": 0, "finished_level": 5},
            {"skill_id": 2, "queue_position": 1, "finished_level": 4},
        ], self.char))
        self.assertEqual(len(skills_summary(self.db, [self.char.id])["queue"]), 2)

        # 队列被清空 → 库里也要空
        q.persist(self.db, self.char, [])
        self.assertEqual(len(skills_summary(self.db, [self.char.id])["queue"]), 0)

    def test_queue_parses_time(self) -> None:
        q = SkillQueueGetter()
        rows = q.convert(
            [{"skill_id": 1, "queue_position": 0, "finish_date": "2026-12-10T08:30:00Z"}],
            self.char,
        )
        self.assertIsNotNone(rows[0]["finish_date"])
        self.assertEqual(rows[0]["finish_date"].year, 2026)


class TestSkillsFetchReturnType(unittest.TestCase):
    """`client.get()` 返回 `(json, headers)` 元组。

    fetch 如果直接把它返回，convert 收到元组 → isinstance(dict) 判否 →
    静默变成空列表：任务状态 ok，但一条数据都没写。踩过一次，必须钉住。
    """

    class FakeClient:
        def __init__(self, payload):
            self.payload = payload

        def get(self, path, params=None):  # noqa: ANN001
            return self.payload, {"x-pages": "1"}

    def setUp(self) -> None:
        self.db = make_db()
        self.user = User(display_name="op")
        self.db.add(self.user)
        self.db.commit()
        self.char = Character(user_id=self.user.id, character_id=1001, name="a")
        self.db.add(self.char)
        self.db.commit()

    def tearDown(self) -> None:
        self.db.close()

    def test_skills_fetch_unwraps_tuple(self) -> None:
        payload = {"total_sp": 1, "skills": [{"skill_id": 3300}]}
        out = SkillsGetter().fetch(self.FakeClient(payload), self.char)
        self.assertIsInstance(out, dict, "fetch 必须解包，不能把元组传下去")
        self.assertIn("skills", out)

    def test_skillqueue_fetch_unwraps_tuple(self) -> None:
        payload = [{"skill_id": 3300, "queue_position": 0}]
        out = SkillQueueGetter().fetch(self.FakeClient(payload), self.char)
        self.assertIsInstance(out, list, "skillqueue 返回列表，不能是元组")

    def test_end_to_end_through_convert_and_persist(self) -> None:
        """fetch → convert → persist 走一遍，库里必须真的有数据。"""
        payload = {
            "total_sp": 256000,
            "skills": [
                {"skill_id": 3300, "active_skill_level": 5, "trained_skill_level": 5, "skillpoints_in_skill": 256000},
            ],
        }
        g = SkillsGetter()
        raw = g.fetch(self.FakeClient(payload), self.char)
        rows = g.convert(raw, self.char)
        self.assertEqual(len(rows), 1)
        g.persist(self.db, self.char, rows)
        self.assertEqual(skills_summary(self.db, [self.char.id])["skill_count"], 1)

    def test_empty_does_not_wipe_existing(self) -> None:
        """返回空时保留已有数据，不要静默清空。"""
        g = SkillsGetter()
        g.persist(self.db, self.char, g.convert(
            {"skills": [{"skill_id": 1, "skillpoints_in_skill": 100}]}, self.char
        ))
        self.assertEqual(skills_summary(self.db, [self.char.id])["skill_count"], 1)

        written = g.persist(self.db, self.char, [])
        self.assertEqual(written, 0)
        self.assertEqual(
            skills_summary(self.db, [self.char.id])["skill_count"], 1,
            "空结果不该把已有技能清掉",
        )


class TestSkillAutoRefresh(unittest.TestCase):
    """技能点每小时都在变：技能任务必须在自动白名单里，否则页面会一直显示旧值。"""

    def test_skills_in_auto_tasks(self) -> None:
        from app.core.config import settings

        tasks = settings.auto_task_list
        self.assertIn("skills", tasks, "skills 不在 AUTO_TASKS 里，调度器永远不会刷新技能点")
        self.assertIn("skillqueue", tasks)

    def test_skills_getter_has_fresh_ttl(self) -> None:
        from app.services.esi.getters.skills import SkillQueueGetter, SkillsGetter

        # 训练中的技能每小时都会涨，TTL 不能是一天
        self.assertLessEqual(SkillsGetter.default_ttl, 3600)
        self.assertLessEqual(SkillQueueGetter.default_ttl, 1800)
        self.assertGreaterEqual(SkillsGetter.default_ttl, 600, "太短会浪费 ESI 配额")

    def test_summary_reports_freshness(self) -> None:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from app.db import Base
        from app.models import Character, CharacterSkill, User
        from app.services.esi.getters.skills import skills_summary

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, expire_on_commit=False)()
        try:
            user = User(display_name="u", settings_json="{}")
            db.add(user)
            db.flush()
            ch = Character(user_id=user.id, character_id=42, name="c")
            db.add(ch)
            db.flush()
            db.add_all([
                CharacterSkill(character_id=ch.id, skill_id=1, active_level=5,
                               trained_level=5, skillpoints=1_000),
                CharacterSkill(character_id=ch.id, skill_id=2, active_level=1,
                               trained_level=3, skillpoints=250),
            ])
            db.commit()
            summary = skills_summary(db, [ch.id])
            self.assertEqual(summary["total_sp"], 1250)
            self.assertIsNotNone(summary["updated_at"], "缺少 updated_at，页面无法提示数据新鲜度")
        finally:
            db.close()

    def test_empty_summary_has_updated_at_key(self) -> None:
        from app.services.esi.getters.skills import skills_summary

        self.assertIsNone(skills_summary(None, [])["updated_at"])


if __name__ == "__main__":
    unittest.main()