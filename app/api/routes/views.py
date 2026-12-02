"""保存的筛选方案：把当前筛选/排序/价格模式存下来，下次一键切回。"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.db import get_db, utcnow
from app.models import SavedView, User

router = APIRouter(prefix="/api", tags=["views"])

# 只接受这些键，别把整个 state 原样存进来（将来前端加字段就漏进库里了）。
# 键名与前端 state 保持一致（camelCase），省掉一层翻译。
ALLOWED_KEYS = {
    "q",
    "category",
    "group",
    "tech",
    "locationId",
    "min_value",
    "max_value",
    "mode",
    "sort",
    "order",
    "collapse",
    "summaryDim",
}


def _clean(query: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(query, dict):
        return {}
    return {k: v for k, v in query.items() if k in ALLOWED_KEYS}


def _to_out(row: SavedView) -> dict[str, Any]:
    try:
        query = json.loads(row.query_json or "{}")
    except ValueError:
        query = {}
    return {
        "id": row.id,
        "name": row.name,
        "query": query,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


@router.get("/views")
def list_views(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.scalars(
        select(SavedView).where(SavedView.user_id == user.id).order_by(SavedView.name)
    )
    return {"data": [_to_out(r) for r in rows]}


@router.post("/views")
def save_view(
    payload: dict[str, Any],
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """新建或同名覆盖。名字重了不报错，直接更新——用户想的就是「存到这个名字下」。"""
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="方案名不能为空")
    if len(name) > 64:
        raise HTTPException(status_code=400, detail="方案名太长（最多 64 字）")

    query = _clean(payload.get("query"))
    row = db.scalar(
        select(SavedView).where(SavedView.user_id == user.id, SavedView.name == name)
    )
    created = row is None
    if row is None:
        row = SavedView(user_id=user.id, name=name)
        db.add(row)
    row.query_json = json.dumps(query, ensure_ascii=False)
    row.updated_at = utcnow()
    db.commit()
    return {"data": {**_to_out(row), "created": created}}


@router.delete("/views/{view_id}")
def delete_view(
    view_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    row = db.get(SavedView, view_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404, detail="方案不存在")
    db.delete(row)
    db.commit()
    return {"data": {"ok": True, "id": view_id}}


@router.get("/views/preview")
def preview_view(
    view: int = Query(..., description="方案 id"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """方案存下来那一刻的查询条件，前端拿它覆盖当前 state。"""
    row = db.get(SavedView, view)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404, detail="方案不存在")
    return {"data": _to_out(row)}