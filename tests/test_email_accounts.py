"""邮箱账号：注册 / 登录 / 认领老账号 / 按邮箱隔离角色。

核心断言只有一条：**邮箱是可见性的边界**。同一个邮箱换设备看到同样的角色，
不同邮箱互相看不见、也抢不走对方的角色。
"""
from __future__ import annotations

import unittest

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.api.deps import all_user_characters, user_characters
from app.core.config import settings
from app.db import Base
from app.models import Character, User
from app.services import accounts


def make_db():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record):  # noqa: ANN001
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


class AccountScopeTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self._saved = (settings.scope_mode, settings.allow_signup, settings.claim_legacy_on_signup)
        settings.allow_signup = True
        settings.claim_legacy_on_signup = True
        settings.scope_mode = "auto"

    def tearDown(self) -> None:
        settings.scope_mode, settings.allow_signup, settings.claim_legacy_on_signup = self._saved
        self.db.close()

    def _char(self, user: User, name: str, cid: int, device: str | None = "dev-A") -> Character:
        character = Character(user_id=user.id, character_id=cid, name=name, device_id=device)
        self.db.add(character)
        self.db.commit()
        return character


class TestRegisterAndLogin(AccountScopeTestBase):
    def test_register_normalizes_email_and_hashes_password(self) -> None:
        result = accounts.register(self.db, "  Pilot@Example.COM ", "s3cret-pass")
        self.assertEqual(result.user.email, "pilot@example.com")
        self.assertIsNotNone(result.user.password_hash)
        self.assertNotIn("s3cret-pass", result.user.password_hash or "")
        self.assertTrue(accounts.verify_password("s3cret-pass", result.user.password_hash))
        self.assertFalse(accounts.verify_password("wrong", result.user.password_hash))

    def test_password_length_is_enforced(self) -> None:
        settings.password_min_len = 12
        try:
            with self.assertRaises(accounts.AccountError):
                accounts.register(self.db, "short@example.com", "1234567")
        finally:
            settings.password_min_len = 8

    def test_duplicate_email_rejected(self) -> None:
        accounts.register(self.db, "dup@example.com", "s3cret-pass")
        with self.assertRaises(accounts.AccountError):
            accounts.register(self.db, "DUP@example.com", "s3cret-pass")

    def test_bad_email_rejected(self) -> None:
        with self.assertRaises(accounts.AccountError):
            accounts.register(self.db, "not-an-email", "s3cret-pass")

    def test_authenticate_accepts_correct_and_rejects_wrong(self) -> None:
        accounts.register(self.db, "a@example.com", "s3cret-pass")
        user = accounts.authenticate(self.db, "A@example.com", "s3cret-pass")
        self.assertEqual(user.email, "a@example.com")
        self.assertIsNotNone(user.last_login_at)
        with self.assertRaises(accounts.AccountError):
            accounts.authenticate(self.db, "a@example.com", "nope")

    def test_signup_disabled(self) -> None:
        settings.allow_signup = False
        with self.assertRaises(accounts.AccountError):
            accounts.register(self.db, "closed@example.com", "s3cret-pass")

    def test_first_signup_adopts_sole_legacy_user(self) -> None:
        legacy = User(display_name="operator")
        self.db.add(legacy)
        self.db.commit()
        self._char(legacy, "legacy-1", 9001, device="dev-old")

        result = accounts.register(self.db, "owner@example.com", "s3cret-pass")
        self.assertTrue(result.adopted)
        self.assertEqual(result.adopted_characters, 1)
        self.assertEqual(result.user.id, legacy.id)
        # 老角色还在，且现在归这个邮箱账号
        self.assertEqual(len(all_user_characters(self.db, result.user)), 1)


class TestEmailIsolation(AccountScopeTestBase):
    def test_same_email_sees_characters_across_devices(self) -> None:
        alice = accounts.register(self.db, "alice@example.com", "s3cret-pass").user
        self._char(alice, "a1", 1001, device="laptop")
        self._char(alice, "a2", 1002, device="desktop")

        for device in ("laptop", "desktop", "brand-new-device"):
            alice._device_id = device  # type: ignore[attr-defined]
            seen = {c.name for c in user_characters(self.db, alice)}
            self.assertEqual(seen, {"a1", "a2"}, f"邮箱账号在 {device} 上看不到全部角色")

    def test_different_emails_never_see_each_other(self) -> None:
        alice = accounts.register(self.db, "alice@example.com", "s3cret-pass").user
        bob = accounts.register(self.db, "bob@example.com", "s3cret-pass").user
        self._char(alice, "a1", 1001)
        self._char(bob, "b1", 2001)

        alice._device_id = "dev-A"  # type: ignore[attr-defined]
        bob._device_id = "dev-A"  # type: ignore[attr-defined]
        self.assertEqual([c.name for c in user_characters(self.db, alice)], ["a1"])
        self.assertEqual([c.name for c in user_characters(self.db, bob)], ["b1"])

    def test_legacy_user_still_scoped_by_device(self) -> None:
        legacy = User(display_name="operator")
        self.db.add(legacy)
        self.db.commit()
        self._char(legacy, "a1", 1001, device="dev-A")
        self._char(legacy, "b1", 2001, device="dev-B")

        legacy._device_id = "dev-A"  # type: ignore[attr-defined]
        self.assertEqual([c.name for c in user_characters(self.db, legacy)], ["a1"])

    def test_scope_mode_device_forces_device_filtering(self) -> None:
        settings.scope_mode = "device"
        alice = accounts.register(self.db, "alice@example.com", "s3cret-pass").user
        self._char(alice, "a1", 1001, device="laptop")
        alice._device_id = "desktop"  # type: ignore[attr-defined]
        self.assertEqual(user_characters(self.db, alice), [])

    def test_scope_mode_email_also_covers_legacy_accounts(self) -> None:
        """SCOPE_MODE=email：连没有邮箱的老账号也不再按设备割裂。"""
        settings.scope_mode = "email"
        legacy = User(display_name="operator")
        self.db.add(legacy)
        self.db.commit()
        self._char(legacy, "a1", 1001, device="laptop")
        self._char(legacy, "b1", 2001, device="desktop")

        for device in ("laptop", "desktop", "another-box"):
            legacy._device_id = device  # type: ignore[attr-defined]
            self.assertEqual(
                sorted(c.name for c in user_characters(self.db, legacy)),
                ["a1", "b1"],
                f"email 模式下老账号在 {device} 上仍被设备割裂",
            )

    def test_scope_mode_email_never_leaks_across_users(self) -> None:
        """放宽到 email 模式后，账号边界仍然不能被穿透。"""
        settings.scope_mode = "email"
        legacy = User(display_name="legacy")
        alice = accounts.register(self.db, "alice@example.com", "s3cret-pass").user
        self.db.add(legacy)
        self.db.commit()
        self._char(legacy, "l1", 1001, device="box-1")
        self._char(alice, "a1", 2001, device="box-1")

        self.assertEqual([c.name for c in user_characters(self.db, legacy)], ["l1"])
        self.assertEqual([c.name for c in user_characters(self.db, alice)], ["a1"])


class TestCharacterOwnership(AccountScopeTestBase):
    def test_character_cannot_be_stolen_by_another_email(self) -> None:
        alice = accounts.register(self.db, "alice@example.com", "s3cret-pass").user
        bob = accounts.register(self.db, "bob@example.com", "s3cret-pass").user
        character = self._char(alice, "a1", 1001)

        self.assertTrue(accounts.can_bind_character(self.db, alice, character))
        self.assertFalse(accounts.can_bind_character(self.db, bob, character))

    def test_legacy_owned_character_can_be_claimed(self) -> None:
        legacy = User(display_name="operator")
        self.db.add(legacy)
        self.db.commit()
        character = self._char(legacy, "old", 1001)

        alice = User(email="alice@example.com", display_name="alice")
        self.db.add(alice)
        self.db.commit()
        self.assertTrue(accounts.can_bind_character(self.db, alice, character))

    def test_new_character_binds_to_email_owner(self) -> None:
        alice = accounts.register(self.db, "alice@example.com", "s3cret-pass").user
        self.assertTrue(accounts.can_bind_character(self.db, alice, None))


class TestEmailUniquenessAtDbLevel(AccountScopeTestBase):
    def test_two_users_cannot_share_email(self) -> None:
        self.db.add(User(email="x@example.com", display_name="x"))
        self.db.commit()
        self.db.add(User(email="x@example.com", display_name="y"))
        with self.assertRaises(Exception):
            self.db.commit()
        self.db.rollback()

    def test_many_users_may_have_null_email(self) -> None:
        self.db.add_all([User(display_name="a"), User(display_name="b")])
        self.db.commit()
        emails = list(self.db.scalars(select(User.email)))
        self.assertEqual(emails, [None, None])


if __name__ == "__main__":
    unittest.main()
