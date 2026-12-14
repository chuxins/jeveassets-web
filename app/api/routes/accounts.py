"""邮箱账号路由：注册 / 登录 / 改密 / 状态。

会话走的是同一套服务端会话（`issue_session`），所以设备 cookie、踢出、
滑动续期这些行为跟 EVE 授权登录完全一致；区别只是「身份从哪来」。

隔离怎么落地见 `app/services/accounts.py` 的模块注释，路由层只负责：
邮箱+密码 → 会话 → 前端 reload 后 `/api/me` 会按邮箱账号返回角色。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import defaultdict

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import current_user, issue_session
from app.core.config import settings
from app.db import get_db
from app.models import User
from app.services import accounts

log = logging.getLogger(__name__)
router = APIRouter(tags=["accounts"])

# 登录失败限速：进程内计数即可（单机工具，多进程部署另说）
_FAIL_LOCK = threading.Lock()
_FAILS: dict[str, list[float]] = defaultdict(list)


def _fail_key(email: str, request: Request) -> str:
    ip = request.client.host if request.client else "?"
    return f"{ip}|{email}"


def _too_many_fails(key: str) -> bool:
    now = time.time()
    window = max(30, settings.login_fail_window)
    with _FAIL_LOCK:
        hits = [t for t in _FAILS[key] if now - t < window]
        _FAILS[key] = hits
        return len(hits) >= max(3, settings.login_fail_limit)


def _note_fail(key: str) -> None:
    with _FAIL_LOCK:
        _FAILS[key].append(time.time())


def _clear_fail(key: str) -> None:
    with _FAIL_LOCK:
        _FAILS.pop(key, None)


class EmailCredentialIn(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=256)
    display_name: str | None = Field(default=None, max_length=64)


class PasswordChangeIn(BaseModel):
    old_password: str = Field(default="", max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


def _json(payload: dict, status_code: int = 200) -> Response:
    return Response(
        content=json.dumps(payload, ensure_ascii=False), status_code=status_code, media_type="application/json"
    )


def _login_response(
    request: Request,
    db: Session,
    user: User,
    device_id: str | None = None,
    extra: dict | None = None,
) -> Response:
    response = Response(
        content=json.dumps(
            {
                "ok": True,
                "user_id": user.id,
                "email": user.email,
                "display_name": accounts.describe_account(user),
                **(extra or {}),
            },
            ensure_ascii=False,
        ),
        media_type="application/json",
    )
    # raw_device 传 None：登录要把 device cookie 固定成本次选中的设备，
    # 否则浏览器里残留的旧 device cookie 会和会话对不上，被判「设备不匹配」。
    issue_session(response, request, db, user, None, device_id=device_id)
    return response


@router.get("/auth/email/status")
def email_status(db: Session = Depends(get_db)) -> dict:
    """未登录时前端据此决定显示「登录」还是「注册」，以及要不要提示先登录再授权。"""
    return {
        "data": {
            "signup_open": bool(settings.allow_signup),
            "email_accounts": accounts.count_email_users(db),
            "scope_mode": settings.scope_mode,
            "password_min_len": settings.password_min_len,
            "esi_configured": settings.esi_configured(),
            "mock_mode": settings.mock_mode,
        }
    }


@router.post("/auth/email/register")
def email_register(
    payload: EmailCredentialIn,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    try:
        result = accounts.register(db, payload.email, payload.password, payload.display_name)
    except accounts.AccountError as exc:
        return _json({"ok": False, "detail": str(exc)}, status_code=400)
    log.info(
        "邮箱账号注册：%s（接管老账号=%s，角色 %s 个）",
        result.user.email,
        result.adopted,
        result.adopted_characters,
    )
    return _login_response(
        request,
        db,
        result.user,
        extra={"adopted": result.adopted, "adopted_characters": result.adopted_characters},
    )


@router.post("/auth/email/login")
def email_login(
    payload: EmailCredentialIn,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    try:
        email = accounts.normalize_email(payload.email)
    except accounts.AccountError as exc:
        return _json({"ok": False, "detail": str(exc)}, status_code=400)

    key = _fail_key(email, request)
    if _too_many_fails(key):
        return _json(
            {"ok": False, "detail": "尝试次数过多，请稍后再试"},
            status_code=429,
        )
    try:
        user = accounts.authenticate(db, email, payload.password)
    except accounts.AccountError as exc:
        _note_fail(key)
        return _json({"ok": False, "detail": str(exc)}, status_code=401)
    _clear_fail(key)
    return _login_response(request, db, user)


@router.post("/auth/email/password")
def email_password(
    payload: PasswordChangeIn,
    request: Request,
    db: Session = Depends(get_db),
    jeve_device: str | None = Cookie(default=None, alias=settings.device_cookie),
    user: User = Depends(current_user),
) -> Response:
    if not user.email:
        raise HTTPException(status_code=400, detail="当前账号还没有绑定邮箱")
    try:
        accounts.change_password(db, user, payload.old_password, payload.new_password)
    except accounts.AccountError as exc:
        return _json({"ok": False, "detail": str(exc)}, status_code=400)
    log.info("邮箱账号改密：%s", user.email)
    # 改密后轮换会话：旧 cookie 立刻作废，防止泄露的会话继续用
    from app.api.deps import revoke_session

    revoke_session(db, request.cookies.get(settings.session_cookie))
    return _login_response(request, db, user, extra={"rotated": True})
