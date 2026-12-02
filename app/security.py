"""token 加密与会话签名。"""
from __future__ import annotations

import base64
import hashlib
import os
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.core.config import settings

_SALT = b"jeve-web-token-v1"


def _key() -> bytes:
    """由 SECRET_KEY 派生 32 字节 AES 密钥（部署时更换 SECRET_KEY 即可轮换）。"""
    return hashlib.sha256(settings.secret_key.encode("utf-8") + _SALT).digest()


def encrypt_str(plain: str | None) -> str | None:
    if not plain:
        return None
    nonce = os.urandom(12)
    blob = AESGCM(_key()).encrypt(nonce, plain.encode("utf-8"), None)
    return base64.urlsafe_b64encode(nonce + blob).decode("ascii")


def decrypt_str(cipher: str | None) -> str | None:
    if not cipher:
        return None
    raw = base64.urlsafe_b64decode(cipher.encode("ascii"))
    return AESGCM(_key()).decrypt(raw[:12], raw[12:], None).decode("utf-8")


_serializer = URLSafeTimedSerializer(settings.secret_key, salt="jeve-web-session")


def sign_session(payload: dict) -> str:
    return _serializer.dumps(payload)


def read_session(token: str | None) -> dict | None:
    if not token:
        return None
    try:
        return _serializer.loads(token, max_age=settings.session_max_age)
    except (BadSignature, SignatureExpired):
        return None


def new_session_id() -> str:
    """会话 id：足够长的随机串，直接当 cookie 值。

    不需要再签名——它本身就是不可猜的，服务端拿它查库即可。
    """
    return secrets.token_urlsafe(32)


def sign_device(device_id: str) -> str:
    """设备 cookie 也签一下，防止被随手改成一个不存在的 id。"""
    return _serializer.dumps({"did": device_id})


def read_device(token: str | None) -> str | None:
    if not token:
        return None
    try:
        payload = _serializer.loads(token, max_age=settings.device_max_age)
    except (BadSignature, SignatureExpired):
        return None
    did = payload.get("did")
    return str(did) if did else None


def new_device_id() -> str:
    return secrets.token_hex(16)


# UA 里能认出来的浏览器/系统，用来给设备起个能看懂的名字
_UA_RULES = (
    ("Edg/", "Edge"),
    ("OPR/", "Opera"),
    ("Firefox/", "Firefox"),
    ("Chrome/", "Chrome"),
    ("Safari/", "Safari"),
    ("curl/", "curl"),
    ("python-httpx", "Python"),
    ("Python/", "Python"),
)
_OS_RULES = (
    ("Windows NT 10", "Windows"),
    ("Windows NT 6", "Windows"),
    ("Windows", "Windows"),
    ("iPhone", "iOS"),
    ("iPad", "iPadOS"),
    ("Mac OS X", "macOS"),
    ("Android", "Android"),
    ("Linux", "Linux"),
)


def describe_device(user_agent: str | None) -> str:
    """把 UA 翻译成「Chrome / Windows」这种一眼能认的名字。"""
    ua = user_agent or ""
    browser = next((name for token, name in _UA_RULES if token in ua), "")
    system = next((name for token, name in _OS_RULES if token in ua), "")
    parts = [p for p in (browser, system) if p]
    if parts:
        return " / ".join(parts)
    return (ua[:40] + "…") if len(ua) > 40 else (ua or "未知设备")
