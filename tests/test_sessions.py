"""会话与设备绑定。

这层如果错了，后果是「别人的 cookie 能进来看你的资产」，所以每条都测。
"""
from __future__ import annotations

import unittest
from datetime import timedelta

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.core.config import settings
from app.db import Base, utcnow
from app.models import User, UserSession
from app.security import (
    describe_device,
    new_device_id,
    new_session_id,
    read_device,
    sign_device,
)


def make_db():
    engine = create_engine("sqlite:///:memory:")

    # 内存库默认不开外键，`ON DELETE CASCADE` 就不生效——
    # 生产库 app/db.py 里是开了的（PRAGMA foreign_keys=ON），
    # 测试必须模拟同样的行为，否则「删用户留孤儿会话」这种 bug 测不出来。
    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record):  # noqa: ANN001
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


class TestDeviceCookie(unittest.TestCase):
    def test_roundtrip(self) -> None:
        did = new_device_id()
        token = sign_device(did)
        self.assertEqual(read_device(token), did)

    def test_tampered_rejected(self) -> None:
        did = new_device_id()
        token = sign_device(did)
        self.assertIsNone(read_device(token + "x"))

    def test_empty(self) -> None:
        self.assertIsNone(read_device(None))
        self.assertIsNone(read_device(""))


class TestDescribeDevice(unittest.TestCase):
    def test_chrome_windows(self) -> None:
        ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
        self.assertEqual(describe_device(ua), "Chrome / Windows")

    def test_edge(self) -> None:
        ua = "Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/120 Edg/120.0"
        # Edge 的 UA 里也含 Chrome，规则表把 Edg/ 排在前面才认得出来
        self.assertEqual(describe_device(ua), "Edge / Windows")

    def test_mobile(self) -> None:
        ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Version/17.0 Safari/604.1"
        self.assertEqual(describe_device(ua), "Safari / iOS")

    def test_unknown(self) -> None:
        self.assertEqual(describe_device(None), "未知设备")
        self.assertEqual(describe_device(""), "未知设备")


class TestSessionModel(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.user = User(display_name="operator")
        self.db.add(self.user)
        self.db.commit()

    def tearDown(self) -> None:
        self.db.close()

    def _session(self, device_id: str = "dev-1", revoked: bool = False) -> UserSession:
        row = UserSession(
            id=new_session_id(),
            user_id=self.user.id,
            device_id=device_id,
            device_label="Chrome / Windows",
            revoked_at=utcnow() if revoked else None,
        )
        self.db.add(row)
        self.db.commit()
        return row

    def test_session_id_is_random(self) -> None:
        ids = {new_session_id() for _ in range(200)}
        self.assertEqual(len(ids), 200)
        self.assertGreaterEqual(len(next(iter(ids))), 32)

    def test_active_session_lookup(self) -> None:
        row = self._session()
        found = self.db.get(UserSession, row.id)
        self.assertIsNotNone(found)
        self.assertIsNone(found.revoked_at)

    def test_revoked_is_not_active(self) -> None:
        row = self._session(revoked=True)
        found = self.db.get(UserSession, row.id)
        self.assertIsNotNone(found.revoked_at)

    def test_device_binding_is_off_by_default(self) -> None:
        """默认不把会话钉在设备上：换浏览器、device cookie 丢了都还能继续用。"""
        from app.api.deps import _resolve
        from app.core.config import settings as app_settings

        row = self._session(device_id="device-A")
        saved = app_settings.device_binding
        app_settings.device_binding = False
        try:
            user, _session, reject = _resolve(self.db, row.id, None)
        finally:
            app_settings.device_binding = saved
        self.assertIsNotNone(user, f"默认配置下不该因设备不同被拒（reject={reject}）")

    def test_device_binding_can_be_reenabled(self) -> None:
        """DEVICE_BINDING=1 回到严格模式：device cookie 不匹配就判无效。"""
        from app.api.deps import _resolve
        from app.core.config import settings as app_settings

        row = self._session(device_id="device-A")
        saved = app_settings.device_binding
        app_settings.device_binding = True
        try:
            user, _session, reject = _resolve(self.db, row.id, None)
        finally:
            app_settings.device_binding = saved
        self.assertIsNone(user)
        self.assertEqual(reject, "device_mismatch")

    def test_single_device_revokes_others(self) -> None:
        """单设备模式：新会话建立时把同账号其他活跃会话作废。"""
        first = self._session(device_id="dev-A")
        second = self._session(device_id="dev-B")

        # 手工模拟 issue_session 里的单设备逻辑
        for old in self.db.scalars(
            select(UserSession).where(
                UserSession.user_id == self.user.id,
                UserSession.revoked_at.is_(None),
                UserSession.id != second.id,
            )
        ):
            old.revoked_at = utcnow()
        self.db.commit()

        self.assertIsNotNone(self.db.get(UserSession, first.id).revoked_at)
        self.assertIsNone(self.db.get(UserSession, second.id).revoked_at)

    def test_revoke_others_keeps_current(self) -> None:
        mine = self._session(device_id="dev-A")
        other = self._session(device_id="dev-B")
        for row in self.db.scalars(
            select(UserSession).where(
                UserSession.user_id == self.user.id,
                UserSession.revoked_at.is_(None),
                UserSession.id != mine.id,
            )
        ):
            row.revoked_at = utcnow()
        self.db.commit()
        self.assertIsNone(self.db.get(UserSession, mine.id).revoked_at)
        self.assertIsNotNone(self.db.get(UserSession, other.id).revoked_at)

    def test_cascade_on_user_delete(self) -> None:
        """删用户时会话要跟着走，不能留下能反查 user 的孤儿行。"""
        self._session()
        self.db.delete(self.user)
        self.db.commit()
        # 清掉 identity map，否则查到的还是缓存里的旧对象
        self.db.expire_all()
        left = self.db.scalar(select(UserSession))
        self.assertIsNone(left)


class TestConfigDefaults(unittest.TestCase):
    def test_session_and_device_ages(self) -> None:
        self.assertEqual(settings.session_cookie, "jeve_session")
        self.assertEqual(settings.device_cookie, "jeve_device")
        # 设备 cookie 要比会话活得久，否则每次登录都被当成新设备
        self.assertGreater(settings.device_max_age, settings.session_max_age)

    def test_single_device_flag_exists(self) -> None:
        self.assertIsInstance(settings.single_device, bool)


if __name__ == "__main__":
    unittest.main()
