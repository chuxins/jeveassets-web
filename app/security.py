"""token 加密与会话签名。"""
from __future__ import annotations

import base64
import hashlib
import os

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
