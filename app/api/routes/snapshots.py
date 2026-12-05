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
    killmails: bool = True,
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
    # killmails=0 时不查 KM：舰船损失就只显示成普通清空，也不会打网络
    return {
        "data": snapshot_service.movement(
            db, ids, mode=mode, limit=limit, with_killmails=killmails
        )
    }


@router.get("/snapshots/movement/explain")
def movement_explain(
    type_id: int,
    character_id: int | None = None,
    mode: str = valuation.DEFAULT_MODE,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """正文里点【原因】标签：这件物品的去向证据。

    每条证据带置信度——合同/KM 是「高」（数据里直接写了这件物品），
    同账号内转移是「中」，市场与钱包流水是「低」（流水不带物品类型）。
    """
    from fastapi import HTTPException

    from app.services.explain import explain_item

    characters = resolve_character_scope(db, user, character_id)
    ids = [c.id for c in characters]
    if mode not in valuation.PRICE_MODES:
        mode = valuation.DEFAULT_MODE
    since, until = snapshot_service.movement_window(db, ids, mode)
    if since is None or until is None:
        raise HTTPException(status_code=400, detail="至少要有两天快照才能查去向")
    return {"data": explain_item(db, ids, int(type_id), since, until)}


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