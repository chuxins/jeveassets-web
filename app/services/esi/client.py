"""ESI HTTP 客户端：expires 头、错误限流、重试、分页。

对应上游 io/shared/AbstractGetter 里的 updateApi/checkErrors 逻辑。
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import utcnow
from app.models import Character
from app.security import decrypt_str
from app.services.esi import oauth
from app.services.esi.budget import budget

log = logging.getLogger(__name__)

ERROR_LIMIT_FLOOR = 20  # 剩余错误配额低于此值就停手（上游同思路）
MAX_RETRIES = 3


class EsiError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, body: str | None = None):
        super().__init__(message)
        self.status = status
        self.body = body


class EsiAuthError(EsiError):
    """401/403：token 失效或缺 scope。"""


class EsiRateLimited(EsiError):
    """错误配额耗尽，需要在 reset_at 之后重试。"""

    def __init__(self, message: str, reset_at: datetime):
        super().__init__(message, status=420)
        self.reset_at = reset_at


def parse_expires(headers: httpx.Headers) -> datetime | None:
    """解析 ESI 响应头 expires（RFC 1123）。解析失败返回 None，由调用方用默认 TTL 兜底。"""
    raw = headers.get("expires")
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def error_limit_state(headers: httpx.Headers) -> tuple[int | None, datetime | None]:
    remain = headers.get("x-esi-error-limit-remain")
    reset = headers.get("x-esi-error-limit-reset")
    try:
        remain_i = int(remain) if remain is not None else None
    except ValueError:
        remain_i = None
    reset_at = None
    if reset is not None:
        try:
            reset_at = utcnow() + timedelta(seconds=int(reset))
        except ValueError:
            reset_at = None
    return remain_i, reset_at


class EsiClient:
    def __init__(self, db: Session, character: Character | None = None):
        self.db = db
        self.character = character
        self.last_headers: httpx.Headers | None = None
        self._client = httpx.Client(
            base_url=settings.esi_base_url,
            timeout=30,
            headers={
                "User-Agent": settings.esi_user_agent,
                "Accept": "application/json",
                **({"X-Compatibility-Date": settings.esi_compatibility_date} if settings.esi_compatibility_date else {}),
            },
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "EsiClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---- token ----
    def _access_token(self) -> str:
        if self.character is None:
            raise EsiAuthError("匿名请求不需要 token")
        token = decrypt_str(self.character.access_token)
        expires = self.character.token_expires
        if not token or (expires and expires <= utcnow() + timedelta(seconds=60)):
            token = oauth.refresh_character_token(self.character)
            self.db.commit()
        return token

    # ---- 请求 ----
    def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        attempt = 0
        while True:
            attempt += 1
            headers = dict(kwargs.pop("headers", {}) or {})
            if self.character is not None:
                headers["Authorization"] = f"Bearer {self._access_token()}"
            # 全局配额协调：错误配额是全 IP 共享的，多作业并发时靠这把锁排队
            with budget.slot():
                try:
                    resp = self._client.request(method, path, headers=headers, **kwargs)
                except httpx.HTTPError as exc:
                    if attempt >= MAX_RETRIES:
                        raise EsiError(f"网络错误: {exc}") from exc
                    time.sleep(0.5 * attempt)
                    continue

            self.last_headers = resp.headers
            remain, reset_at = error_limit_state(resp.headers)
            budget.note(remain, reset_at)
            if remain is not None and remain < ERROR_LIMIT_FLOOR:
                raise EsiRateLimited(
                    f"ESI 错误配额剩余 {remain}，冷却至 {reset_at}",
                    reset_at=reset_at or utcnow() + timedelta(seconds=60),
                )

            if resp.status_code == 304:
                return resp
            if resp.status_code in (401, 403):
                raise EsiAuthError(
                    f"ESI 鉴权失败 {resp.status_code}: {resp.text[:200]}",
                    status=resp.status_code,
                    body=resp.text,
                )
            if resp.status_code in (420, 429) and attempt < MAX_RETRIES:
                time.sleep(1.0 * attempt)
                continue
            if resp.status_code >= 500 and attempt < MAX_RETRIES:
                time.sleep(1.0 * attempt)
                continue
            if resp.status_code >= 400:
                raise EsiError(
                    f"ESI 请求失败 {resp.status_code}: {resp.text[:300]}",
                    status=resp.status_code,
                    body=resp.text,
                )
            return resp

    def get(self, path: str, params: dict | None = None) -> tuple[object, httpx.Headers]:
        resp = self.request("GET", path, params=params)
        return resp.json(), resp.headers

    def get_pages(self, path: str, params: dict | None = None, max_pages: int = 50) -> list[object]:
        """按 X-Pages 翻页；单页端点也能安全使用（X-Pages 缺省视为 1）。"""
        out: list[object] = []
        page = 1
        while page <= max_pages:
            query = dict(params or {})
            query["page"] = page
            data, headers = self.get(path, query)
            if isinstance(data, list):
                out.extend(data)
            else:
                out.append(data)
                return out
            pages = int(headers.get("x-pages", "1") or 1)
            if page >= pages:
                break
            page += 1
        return out

    def post(self, path: str, json_body: object) -> object:
        resp = self.request("POST", path, json=json_body)
        return resp.json()