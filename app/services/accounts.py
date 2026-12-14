"""邮箱账号：把「谁看得见哪些角色」从设备绑定升级成账号绑定。

**为什么必须自己建**：EVE SSO 回跳的 JWT 里没有邮箱——只有 `sub` / `name` /
`owner` / `exp` / `scope` 这些字段。所以「用邮箱做角色隔离」不可能从 EVE 拿，
只能在本服务里加一层本地账号：

    邮箱 + 密码 → 会话 → 授权回来的 EVE 角色挂到这个邮箱账号下

隔离语义：

- 同一个邮箱，在**任何设备**登录都看到同一套角色（设备不再是边界）；
- 不同邮箱互相看不见对方的角色，也抢不走对方的角色（`can_bind_character`）；
- 没有邮箱的老账号（设备隔离时代建的）继续按设备过滤，升级不会把数据打散。

密码用标准库 `hashlib.scrypt`，不引新依赖；格式自带参数，将来换算法能平滑迁移。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import utcnow
from app.models import Character, User

# 只用「够用就好」的邮箱形状校验：local@domain.tld，不追求 RFC 5322 全集
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)+$")

# scrypt 参数：14 位 N 约 16 MB / 次，单机登录足够，且不依赖外部库
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_LEN = 64
_HASH_PREFIX = "scrypt"


class AccountError(ValueError):
    """账号操作的业务错误，message 直接给人看。"""


@dataclass
class RegisterResult:
    user: User
    adopted: bool = False
    adopted_characters: int = 0


# ---------- 邮箱 / 密码 ----------

def normalize_email(raw: str | None) -> str:
    email = (raw or "").strip().lower()
    if not email or not EMAIL_RE.match(email):
        raise AccountError("邮箱格式不正确")
    if len(email) > 255:
        raise AccountError("邮箱太长")
    return email


def describe_account(user: User) -> str:
    """账号的展示名：有邮箱就用邮箱，没有就用老 display_name。"""
    return user.email or user.display_name or f"user-{user.id}"


def hash_password(password: str) -> str:
    if password is None:
        raise AccountError("密码不能为空")
    if len(password) < settings.password_min_len:
        raise AccountError(f"密码至少 {settings.password_min_len} 位")
    if len(password) > 256:
        raise AccountError("密码太长")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_LEN
    )
    return "$".join(
        [
            _HASH_PREFIX,
            str(SCRYPT_N),
            str(SCRYPT_R),
            str(SCRYPT_P),
            base64.b64encode(salt).decode("ascii"),
            base64.b64encode(digest).decode("ascii"),
        ]
    )


def verify_password(password: str | None, stored: str | None) -> bool:
    if not password or not stored:
        return False
    try:
        algo, n, r, p, salt_b64, digest_b64 = stored.split("$")
        if algo != _HASH_PREFIX:
            return False
        salt = base64.b64decode(salt_b64)
        expect = base64.b64decode(digest_b64)
        got = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expect),
        )
        return hmac.compare_digest(got, expect)
    except (ValueError, TypeError):
        return False


# ---------- 查询 ----------

def find_by_email(db: Session, raw_email: str) -> User | None:
    try:
        email = normalize_email(raw_email)
    except AccountError:
        return None
    return db.scalar(select(User).where(User.email == email))


def count_email_users(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(User).where(User.email.is_not(None))) or 0)


def total_users(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(User)) or 0)


def _sole_legacy_user(db: Session) -> User | None:
    """「唯一一个没有邮箱的老账号」——首次注册可以接管它。

    条件刻意收紧：库里只有一个 user，且它没有邮箱。多用户库里绝不自动认领，
    否则第一个注册的人会把别人授权过的角色一并拿走。
    """
    if not settings.claim_legacy_on_signup:
        return None
    if total_users(db) != 1:
        return None
    user = db.scalar(select(User))
    if user is None or user.email:
        return None
    return user


# ---------- 注册 / 登录 / 改密 ----------

def register(db: Session, raw_email: str, password: str, display_name: str | None = None) -> RegisterResult:
    """注册邮箱账号。若满足「唯一老账号」条件，顺手接管它的全部角色。"""
    email = normalize_email(raw_email)
    if not settings.allow_signup:
        raise AccountError("本实例未开放注册")
    if db.scalar(select(User).where(User.email == email)) is not None:
        raise AccountError("这个邮箱已经注册过了")

    password_hash = hash_password(password)

    legacy = _sole_legacy_user(db)
    if legacy is not None:
        adopted_count = int(
            db.scalar(select(func.count()).select_from(Character).where(Character.user_id == legacy.id)) or 0
        )
        legacy.email = email
        legacy.password_hash = password_hash
        legacy.last_login_at = utcnow()
        if display_name:
            legacy.display_name = display_name[:64]
        db.commit()
        return RegisterResult(user=legacy, adopted=True, adopted_characters=adopted_count)

    user = User(
        email=email,
        password_hash=password_hash,
        display_name=(display_name or email.split("@", 1)[0])[:64],
        last_login_at=utcnow(),
    )
    db.add(user)
    db.commit()
    return RegisterResult(user=user)


def authenticate(db: Session, raw_email: str, password: str) -> User:
    """校验邮箱 + 密码；失败一律同一句话，避免被拿来枚举账号。"""
    email = normalize_email(raw_email)
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(password, user.password_hash):
        raise AccountError("邮箱或密码不正确")
    user.last_login_at = utcnow()
    db.commit()
    return user


def change_password(db: Session, user: User, old_password: str, new_password: str) -> None:
    if user.password_hash and not verify_password(old_password, user.password_hash):
        raise AccountError("原密码不正确")
    user.password_hash = hash_password(new_password)
    db.commit()


def set_password(db: Session, user: User, new_password: str) -> None:
    """管理员 / 引导用：不校验原密码。"""
    user.password_hash = hash_password(new_password)
    db.commit()


# ---------- 角色归属 ----------

def can_bind_character(db: Session, user: User, character: Character | None) -> bool:
    """这个角色能不能挂到 user 名下。

    角色是**独占**的：已经属于另一个邮箱账号的角色，再授权也不许改归属，
    否则任何人只要知道角色 ID 就能把它从别人账号里抢走（EVE 授权确实只能
    证明「你控制这个角色」，但抢归属会破坏隔离这件事本身）。
    没有邮箱的历史账号不设限，方便升级时把老角色收编进来。
    """
    if character is None:
        return True
    if character.user_id == user.id:
        return True
    owner = db.get(User, character.user_id)
    if owner is None:
        return True
    return not owner.email
