"""设备级角色可见性。

规则：角色绑定在授权它的那台设备上，换设备就看不见。
抓取不受影响——调度器抓所有角色，数据不会因为你不看它就变旧。
"""
from __future__ import annotations

import unittest

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.api.deps import all_user_characters, user_characters
from app.db import Base
from app.models import Character, User


def make_db():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record):  # noqa: ANN001
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


class TestDeviceVisibility(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.user = User(display_name="operator")
        self.db.add(self.user)
        self.db.commit()

    def tearDown(self) -> None:
        self.db.close()

    def _char(self, name: str, device: str | None, cid: int) -> Character:
        c = Character(user_id=self.user.id, character_id=cid, name=name, device_id=device)
        self.db.add(c)
        self.db.commit()
        return c

    def _as_device(self, device: str | None) -> User:
        """模拟 current_user 给 user 挂上 _device_id。"""
        self.user._device_id = device  # type: ignore[attr-defined]
        return self.user

    def test_only_own_device_visible(self) -> None:
        self._char("a1", "device-A", 1001)
        self._char("a2", "device-A", 1002)
        self._char("b1", "device-B", 2001)

        seen_a = user_characters(self.db, self._as_device("device-A"))
        self.assertEqual([c.name for c in seen_a], ["a1", "a2"])

        seen_b = user_characters(self.db, self._as_device("device-B"))
        self.assertEqual([c.name for c in seen_b], ["b1"])

    def test_unknown_device_sees_nothing(self) -> None:
        self._char("a1", "device-A", 1001)
        self.assertEqual(user_characters(self.db, self._as_device("device-X")), [])

    def test_orphans_hidden_until_claimed(self) -> None:
        """device_id 为空的老角色，在认领之前任何设备都看不到——
        这是有意的：宁可让用户重新授权一次，也不要把别人的角色漏出去。"""
        self._char("legacy", None, 1001)
        self.assertEqual(user_characters(self.db, self._as_device("device-A")), [])

    def test_claim_makes_it_visible(self) -> None:
        c = self._char("legacy", None, 1001)
        c.device_id = "device-A"  # 授权回调里做的事
        self.db.commit()

        self.assertEqual(len(user_characters(self.db, self._as_device("device-A"))), 1)
        self.assertEqual(user_characters(self.db, self._as_device("device-B")), [])

    def test_no_device_context_returns_all(self) -> None:
        """CLI 脚本 / 测试里没有设备上下文，不能因此什么都查不到。"""
        self._char("a1", "device-A", 1001)
        self._char("b1", "device-B", 2001)
        self.user._device_id = None  # type: ignore[attr-defined]
        self.assertEqual(len(user_characters(self.db, self.user)), 2)

    def test_all_user_characters_ignores_device(self) -> None:
        """调度器和快照要用全集，否则不该看的角色数据会变旧。"""
        self._char("a1", "device-A", 1001)
        self._char("b1", "device-B", 2001)
        self._char("orphan", None, 3001)
        self.assertEqual(len(all_user_characters(self.db, self.user)), 3)

    def test_other_users_never_leak(self) -> None:
        other = User(display_name="someone-else")
        self.db.add(other)
        self.db.commit()
        self.db.add(
            Character(user_id=other.id, character_id=9999, name="theirs", device_id="device-A")
        )
        self.db.commit()

        self._char("mine", "device-A", 1001)
        seen = user_characters(self.db, self._as_device("device-A"))
        # 同一台设备上，别人的角色也不能出现
        self.assertEqual([c.name for c in seen], ["mine"])


class TestSchedulerSeesEverything(unittest.TestCase):
    """调度器直接查 Character 表，不走 user_characters——这条要守住。"""

    def test_scheduler_query_has_no_device_filter(self) -> None:
        import inspect

        from app.services import scheduler

        src = inspect.getsource(scheduler.Scheduler._tick_character if
                                hasattr(scheduler.Scheduler, "_tick_character") else scheduler)
        # 只要有按 device_id 过滤的痕迹就说明改坏了
        self.assertNotIn("device_id", src)


if __name__ == "__main__":
    unittest.main()
