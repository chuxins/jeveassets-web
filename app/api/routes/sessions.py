"""会话与设备管理：列出已登录设备、逐个踢出、登出。

从 `auth.py` 拆出来的：那边只留 OAuth（授权、回调、mock）和 /api/me，
会话相关的会话模型操作放这里，职责更清楚。
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_session, revoke_session
from app.core.config import settings
from app.db import get_db, utcnow
from app.models import User, UserSession

router = APIRouter(tags=["sessions"])


@router.post("/auth/logout")
def logout(
    request: Request,
    db: Session = Depends(get_db),
    jeve_session: str | None = Cookie(default=None, alias=settings.session_cookie),
) -> Response:
    """登出：撤销这条会话（不是只删 cookie——那样服务端还以为有效）。"""
    revoke_session(db, jeve_session)
    response = Response(content=json.dumps({"ok": True}), media_type="application/json")
    response.delete_cookie(settings.session_cookie, path="/")
    return response


# ---------- 设备管理 ----------

@router.get("/sessions")
def list_sessions(
    pair: tuple[User, UserSession] = Depends(current_session),
    db: Session = Depends(get_db),
) -> dict:
    """当前账号的所有活跃会话（= 已登录设备）。"""
    user, mine = pair
    rows = list(
        db.scalars(
            select(UserSession)
            .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
            .order_by(UserSession.last_seen_at.desc())
        )
    )
    data = [
        {
            "id": s.id,
            "device_label": s.device_label,
            "ip": s.ip,
            "user_agent": s.user_agent,
            "created_at": s.created_at,
            "last_seen_at": s.last_seen_at,
            "current": s.id == mine.id,
        }
        for s in rows
    ]
    return {"data": data, "meta": {"count": len(data), "single_device": settings.single_device}}


@router.delete("/sessions/{session_id}")
def revoke_one(
    session_id: str,
    pair: tuple[User, UserSession] = Depends(current_session),
    db: Session = Depends(get_db),
) -> dict:
    """踢掉指定设备。踢自己等于登出。"""
    user, _ = pair
    row = db.get(UserSession, session_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404, detail="会话不存在")
    if row.revoked_at is None:
        row.revoked_at = utcnow()
        db.commit()
    return {"ok": True, "id": session_id, "self": session_id == pair[1].id}


@router.delete("/sessions")
def revoke_others(
    pair: tuple[User, UserSession] = Depends(current_session),
    db: Session = Depends(get_db),
) -> dict:
    """踢掉除当前设备以外的所有会话。"""
    user, mine = pair
    count = 0
    for row in db.scalars(
        select(UserSession).where(
            UserSession.user_id == user.id,
            UserSession.revoked_at.is_(None),
            UserSession.id != mine.id,
        )
    ):
        row.revoked_at = utcnow()
        count += 1
    db.commit()
    return {"ok": True, "revoked": count}


__all__ = ["router"]
