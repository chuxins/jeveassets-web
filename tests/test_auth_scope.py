"""授权相关的边界：scope 记账要准，授权后要能立即重试。"""
from __future__ import annotations

import base64
import json
import unittest
from datetime import timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.api.routes.auth import _reset_failed_tasks
from app.db import Base, utcnow
from app.models import Character, TaskState, User
from app.services.esi import oauth


def make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


def fake_jwt(claims: dict) -> str:
    """造一个只有 payload 有意义的 JWT（oauth 只解 payload，不验签）。"""
    def b64(obj) -> str:
        raw = json.dumps(obj).encode()
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    return f"{b64({'alg': 'none'})}.{b64(claims)}.sig"


def add_character(db, name: str = "chuxins1", char_id: int = 2124544250) -> Character:
    user = db.scalar(select(User))
    if user is None:
        user = User(display_name="operator")
        db.add(user)
        db.flush()
    char = Character(user_id=user.id, character_id=char_id, name=name)
    db.add(char)
    db.commit()
    return char


class TestStoreTokensScopes(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.char = add_character(self.db)

    def tearDown(self) -> None:
        self.db.close()

    def _token(self, scp: list[str] | None) -> dict:
        claims = {"sub": "CHARACTER:EVE:2124544250", "name": "chuxins1"}
        if scp is not None:
            claims["scp"] = scp
        return {"access_token": fake_jwt(claims), "refresh_token": "r", "expires_in": 1200}

    def test_uses_scp_not_requested(self) -> None:
        """库里必须记「实际授予」，不能记「我们请求的」。"""
        requested = ["scope.a", "scope.b", "scope.c"]
        granted = oauth.store_tokens(self.char, self._token(["scope.a", "scope.b"]), requested)
        self.assertEqual(granted, ["scope.a", "scope.b"])
        self.assertEqual(json.loads(self.char.scopes_json), ["scope.a", "scope.b"])

    def test_requested_is_fallback_only(self) -> None:
        """JWT 里真没有 scp 时才退回请求的（老 token 兼容）。"""
        requested = ["scope.x"]
        granted = oauth.store_tokens(self.char, self._token(None), requested)
        self.assertEqual(granted, ["scope.x"])

    def test_absent_scope_returns_granted(self) -> None:
        """用户取消了某项：返回值里不能有它，调用方能据此写 missing_scopes。"""
        requested = ["scope.a", "scope.b", "scope.contracts"]
        granted = oauth.store_tokens(self.char, self._token(["scope.a", "scope.b"]), requested)
        self.assertNotIn("scope.contracts", granted)
        absent = [s for s in requested if s not in set(granted)]
        self.assertEqual(absent, ["scope.contracts"])

    def test_string_scp_is_split(self) -> None:
        token = self._token(None)
        # 某些情况下 scp 是空格分隔的字符串
        claims = {"sub": "CHARACTER:EVE:1", "scp": "scope.a scope.b"}
        token["access_token"] = fake_jwt(claims)
        granted = oauth.store_tokens(self.char, token, ["scope.a"])
        self.assertEqual(granted, ["scope.a", "scope.b"])


class TestResetFailedTasks(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.char = add_character(self.db)

    def tearDown(self) -> None:
        self.db.close()

    def test_reset_moves_next_update_to_past(self) -> None:
        """失败任务被推到未来（退避）；授权后要拉回过去，让它立刻重跑。"""
        self.db.add(
            TaskState(
                character_id=self.char.id,
                task_type="contracts",
                status="error",
                error="missing scope",
                next_update=utcnow() + timedelta(minutes=10),
            )
        )
        self.db.add(
            TaskState(
                character_id=self.char.id,
                task_type="assets",
                status="ok",
                next_update=utcnow() + timedelta(minutes=5),
            )
        )
        self.db.commit()

        reset = _reset_failed_tasks(self.db, self.char.id)
        self.assertEqual(reset, 1)

        err = self.db.scalar(
            select(TaskState).where(
                TaskState.character_id == self.char.id, TaskState.task_type == "contracts"
            )
        )
        self.assertLessEqual(err.next_update, utcnow())
        self.assertIsNone(err.error)

    def test_ok_tasks_untouched(self) -> None:
        future = utcnow() + timedelta(minutes=5)
        self.db.add(
            TaskState(
                character_id=self.char.id,
                task_type="assets",
                status="ok",
                next_update=future,
            )
        )
        self.db.commit()
        self.assertEqual(_reset_failed_tasks(self.db, self.char.id), 0)
        row = self.db.scalar(select(TaskState))
        self.assertGreater(row.next_update, utcnow())

    def test_no_error_tasks(self) -> None:
        self.assertEqual(_reset_failed_tasks(self.db, self.char.id), 0)


if __name__ == "__main__":
    unittest.main()