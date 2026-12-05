"""资产快照与历史曲线接口。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import current_user, resolve_character_scope
from app.db import get_db
from app.models import User
from app.services import snapshot as snapshot_service
from app.services import valuation

router = APIRouter(prefix="/api", tags=["snapshots"])


@router.get("/snapshots")
def list_snapshots(
    character_id: int | None = None,
    days: int = 30,
    mode: str = valuation.DEFAULT_MODE,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """时间序列 + 与上一次的对比。前端拿它画曲线。"""
    characters = resolve_character_scope(db, user, character_id)
    ids = [c.id for c in characters]
    if mode not in valuation.PRICE_MODES:
        mode = valuation.DEFAULT_MODE
    days = min(3650, max(1, int(days or 30)))
    return {"data": snapshot_service.history(db, ids, mode=mode, days=days)}


@router.get("/snapshots/by-category")
def snapshot_by_category(
    character_id: int | None = None,
    mode: str = valuation.DEFAULT_MODE,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """分品类对比最近两天：哪个品类涨得最多、哪个亏了。"""
    characters = resolve_character_scope(db, user, character_id)
    ids = [c.id for c in characters]
    if mode not in valuation.PRICE_MODES:
        mode = valuation.DEFAULT_MODE
    return {"data": snapshot_service.category_delta(db, ids, mode=mode)}


@router.get("/snapshots/movement")
def snapshot_movement(
    character_id: int | None = None,
    mode: str = valuation.DEFAULT_MODE,
    limit: int = 200,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """【较上次】卡片的明细：拆到物品的增减与价格影响。

    比较的两天与卡片上的总额差完全一致（最近两个有快照的日子），
    所以明细加总等于卡片上的数字；对不上就是算错了。
    """
    characters = resolve_character_scope(db, user, character_id)
    ids = [c.id for c in characters]
    if mode not in valuation.PRICE_MODES:
        mode = valuation.DEFAULT_MODE
    return {"data": snapshot_service.movement(db, ids, mode=mode, limit=limit)}


@router.post("/snapshots")
def take_snapshot(
    character_id: int | None = None,
    mode: str = valuation.DEFAULT_MODE,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """立刻记一份今天的快照（同一天重复调用会覆盖，不会重复计点）。"""
    characters = resolve_character_scope(db, user, character_id)
    ids = [c.id for c in characters]
    if mode not in valuation.PRICE_MODES:
        mode = valuation.DEFAULT_MODE
    results = snapshot_service.take(db, ids, mode=mode)
    return {
        "data": [
            {
                "character_id": r.character_id,
                "day": r.day.strftime("%Y-%m-%d"),
                "mode": r.mode,
                "total_value": r.total_value,
                "total_items": r.total_items,
                "by_category": r.by_category,
                "created": r.created,
            }
            for r in results
        ]
    }