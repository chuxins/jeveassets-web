"""ESI OAuth2（PKCE）。对应上游 io/esi/EsiAuth + MicroServe，但回调走固定 HTTP 端点。"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import urlencode

import httpx

from app.core.config import settings
from app.db import utcnow
from app.models import Character
from app.security import decrypt_str, encrypt_str

log = logging.getLogger(__name__)

AUTHORIZE_URL = settings.esi_authorize_url
TOKEN_URL = settings.esi_token_url


class OAuthError(RuntimeError):
    pass


@dataclass
class PendingAuth:
    state: str
    verifier: str
    scopes: list[str]
    created_at: float = field(default_factory=time.time)

    @property
    def expired(self) -> bool:
        return time.time() - self.created_at > 600  # 10 分钟


# P0：进程内一次性 state 存储。P1 换 Redis（多实例必须）。
_PENDING: dict[str, PendingAuth] = {}


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def create_authorize_url(scopes: list[str]) -> str:
    if not settings.esi_configured():
        raise OAuthError("ESI_CLIENT_ID / ESI_CLIENT_SECRET 未配置")
    state = _b64url(secrets.token_bytes(24))
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    _PENDING[state] = PendingAuth(state=state, verifier=verifier, scopes=scopes)
    _gc()
    params = {
        "response_type": "code",
        "redirect_uri": settings.esi_callback_url,
        "client_id": settings.esi_client_id,
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def _gc() -> None:
    for key in [k for k, v in _PENDING.items() if v.expired]:
        _PENDING.pop(key, None)


def take_pending(state: str) -> PendingAuth:
    pending = _PENDING.pop(state, None)
    if pending is None:
        raise OAuthError("state 无效或已使用")
    if pending.expired:
        raise OAuthError("state 已过期，请重新发起授权")
    return pending


def _basic_auth() -> str:
    raw = f"{settings.esi_client_id}:{settings.esi_client_secret}".encode()
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _error_detail(resp: httpx.Response) -> str:
    """EVE SSO 出错时有时给 JSON，有时直接甩一整页 HTML，这里统一压成一句话。"""
    try:
        payload = resp.json()
    except ValueError:
        # HTML 错误页里通常夹着一堆 <script>（GTM 之类），先去脚本再去标签，
        # 否则错误提示会变成半屏 JS 代码，用户根本看不出问题
        text = re.sub(r"<script\b.*?</script>", " ", resp.text[:8000], flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        cleaned = " ".join(text.split())[:160]
        return cleaned or f"EVE 返回了错误页（HTTP {resp.status_code}），未给出可读原因"
    if isinstance(payload, dict):
        err = payload.get("error") or ""
        desc = payload.get("error_description") or payload.get("message") or ""
        joined = f"{err}: {desc}".strip(": ")
        return joined[:250] or "（无错误描述）"
    return str(payload)[:200]


def _token_request(data: dict) -> dict:
    headers = {
        "Authorization": _basic_auth(),
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": settings.esi_user_agent,
    }
    with httpx.Client(timeout=20) as client:
        resp = client.post(TOKEN_URL, data=data, headers=headers)
    if resp.status_code >= 400:
        raise OAuthError(f"token 请求失败 HTTP {resp.status_code}：{_error_detail(resp)}")
    return resp.json()


def exchange_code(code: str, verifier: str) -> dict:
    return _token_request(
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": settings.esi_callback_url,
        }
    )


def refresh(refresh_token: str) -> dict:
    return _token_request({"grant_type": "refresh_token", "refresh_token": refresh_token})


def decode_jwt_claims(token: str) -> dict:
    """只读 JWT payload（不验签：token 来自 login.eveonline.com 的 TLS 通道）。"""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception as exc:  # noqa: BLE001
        raise OAuthError(f"无法解析 access_token: {exc}") from exc


def character_id_from_claims(claims: dict) -> int:
    sub = str(claims.get("sub", ""))
    # sub 形如 CHARACTER:EVE:2112625428
    try:
        return int(sub.rsplit(":", 1)[-1])
    except ValueError as exc:
        raise OAuthError(f"sub 格式异常: {sub}") from exc


def store_tokens(
    character: Character, token: dict, requested: list[str] | None = None
) -> list[str]:
    """写入 token，返回**实际授予**的 scope 列表。

    `granted` 必须以 JWT 的 `scp` 为准——那是 EVE 真正发给你的权限。
    `requested` 只是我们请求的；用户在授权页可以取消其中几项，
    两者不一致时写日志，别让人以为「授权了就该有数据」。

    历史上这里写成 `token.get("scopes") or claims.get("scp") or requested`，
    `token` 响应里根本没有 `scopes` 字段，所以只要 JWT 缺 `scp` 就会把
    「请求的」当成「授予的」记进库——库里显示有权、实际调用 401。
    """
    claims = decode_jwt_claims(token["access_token"])
    character.access_token = encrypt_str(token["access_token"])
    if token.get("refresh_token"):
        character.refresh_token = encrypt_str(token["refresh_token"])
    character.token_expires = utcnow() + timedelta(seconds=int(token.get("expires_in", 1200)))
    character.invalid = False
    if claims.get("name"):
        character.name = claims["name"]

    granted = claims.get("scp")
    if isinstance(granted, str):
        granted = granted.split()
    granted = list(granted or [])
    if not granted:
        # 真的没有 scp 才退回请求的（老 token 可能没有这个字段）
        granted = list(requested or [])

    if granted:
        character.scopes_json = json.dumps(granted)
        character.missing_scopes = json.dumps([])

    if requested:
        absent = [s for s in requested if s not in set(granted)]
        if absent:
            log.warning(
                "角色 %s 授权少了 %s（多半是在授权页取消了）",
                claims.get("name") or character.name,
                ", ".join(absent),
            )
    return granted


def refresh_character_token(character: Character) -> str:
    """刷新并返回明文 access_token（调用方负责 commit）。"""
    plain_refresh = decrypt_str(character.refresh_token)
    if not plain_refresh:
        character.invalid = True
        raise OAuthError("缺少 refresh_token，需要重新授权")
    try:
        token = refresh(plain_refresh)
    except OAuthError:
        character.invalid = True
        raise
    store_tokens(character, token)
    return token["access_token"]