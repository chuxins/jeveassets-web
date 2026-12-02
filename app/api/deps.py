"""路由依赖：会话解析与角色归属校验。"""
from __future__ import annotations

from fastapi import Cookie, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import get_db
from app.models import Character, User
from app.security import read_session


def current_user(
    db: Session = Depends(get_db),
    jeve_session: str | None = Cookie(default=None, alias=settings.session_cookie),
) -> User:
    payload = read_session(jeve_session)
    if not payload or "uid" not in payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录")
    user = db.get(User, int(payload["uid"]))
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="会话已失效")
    return user


def optional_user(
    db: Session = Depends(get_db),
    jeve_session: str | None = Cookie(default=None, alias=settings.session_cookie),
) -> User | None:
    payload = read_session(jeve_session)
    if not payload or "uid" not in payload:
        return None
    return db.get(User, int(payload["uid"]))


def user_characters(db: Session, user: User) -> list[Character]:
    return list(db.scalars(select(Character).where(Character.user_id == user.id).order_by(Character.id)))


def resolve_character_scope(
    db: Session,
    user: User,
    character_id: int | None,
) -> list[Character]:
    """返回本次查询可见的角色集合；越权直接 403。"""
    owned = user_characters(db, user)
    if not owned:
        return []
    owned_ids = {c.id for c in owned}
    if character_id is None:
        return owned
    if character_id not in owned_ids:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="角色不属于当前用户")
    return [c for c in owned if c.id == character_id]