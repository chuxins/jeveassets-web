"""角色管理：列表、刷新 token、移除。"""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.api.deps import current_user, user_characters
from app.db import get_db
from app.models import (
    Asset,
    AssetSnapshotItem,
    Character,
    ItemType,
    MarketOrder,
    TaskState,
    UpdateJob,
    User,
    WalletBalance,
    WalletJournal,
)
from app.schemas import CharacterOut
from app.services import snapshot as snapshot_service
from app.services.esi import oauth

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["characters"])


def serialize(db: Session, character: Character) -> CharacterOut:
    asset_count = int(
        db.scalar(select(func.count()).select_from(Asset).where(Asset.character_id == character.id)) or 0
    )
    last_update = db.scalar(
        select(TaskState.last_run).where(
            TaskState.character_id == character.id, TaskState.task_type == "assets"
        )
    )
    return CharacterOut(
        id=character.id,
        character_id=character.character_id,
        name=character.name,
        corporation_name=character.corporation_name,
        is_corp=character.is_corp,
        scopes=json.loads(character.scopes_json or "[]"),
        missing_scopes=json.loads(character.missing_scopes or "[]"),
        invalid=character.invalid,
        token_ok=bool(character.access_token) and not character.invalid,
        asset_count=asset_count,
        last_assets_update=last_update,
    )


@router.get("/characters", response_model=list[CharacterOut])
def list_characters(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[CharacterOut]:
    return [serialize(db, c) for c in user_characters(db, user)]


@router.post("/characters/{character_pk}/refresh-token", response_model=CharacterOut)
def refresh_token(
    character_pk: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CharacterOut:
    character = db.get(Character, character_pk)
    if character is None or character.user_id != user.id:
        raise HTTPException(status_code=404, detail="角色不存在")
    try:
        oauth.refresh_character_token(character)
    except oauth.OAuthError as exc:
        character.invalid = True
        db.commit()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.commit()
    return serialize(db, character)


@router.delete("/characters/{character_pk}")
def remove_character(
    character_pk: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """彻底删除一个角色：所有业务数据 + 本地保存的 token。

    外键都带了 `ON DELETE CASCADE`，理论上 `db.delete(character)` 就够；
    但这里仍然显式逐表删除——SQLite 的外键开关是连接级的，任何一个连接没开
    `PRAGMA foreign_keys` 就会留下孤儿行。显式删的代价可以忽略，换来的是确定性。

    token（access/refresh）就存在 `characters` 表里，删掉这一行等于删掉凭证。
    """
    character = db.get(Character, character_pk)
    if character is None or character.user_id != user.id:
        raise HTTPException(status_code=404, detail="角色不存在")

    # 快照不跟着删：它们的归属是「账号 + EVE 角色 ID」，不是这一条 characters 行。
    # 只把绑定解掉（character_id → NULL），同一个号再授权回来时由
    # snapshot.rebind_character 接回历史；换到别的邮箱则由回调里的 drop_for_account 清掉。
    detached = snapshot_service.detach_character(db, character)

    removed: dict[str, int] = {}
    if detached:
        removed["asset_snapshot_detached"] = detached
    for model in (Asset, MarketOrder, WalletJournal, WalletBalance, AssetSnapshotItem, TaskState, UpdateJob):
        count = db.execute(delete(model).where(model.character_id == character.id)).rowcount or 0
        if count:
            removed[model.__tablename__] = count

    db.delete(character)
    db.commit()
    log.info("删除角色 %s（%s），清理 %s", character.name, character.character_id, removed)
    return {"ok": True, "character_id": character_pk, "name": character.name, "removed": removed}


@router.get("/characters/health")
def characters_health(
    mode: str = "sell_avg",
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """每个角色一张卡的数据：净值、资产、现金、健康度。

    多角色时一眼看出「哪个号值钱、哪个号出问题了」。
    资产估值用一条聚合查询批量算，不做 N+1。
    """
    from app.services import valuation
    from app.services.assets_query import value_expr

    characters = user_characters(db, user)
    if not characters:
        return {"data": [], "summary": {"total": 0, "ok": 0, "degraded": 0, "broken": 0}}

    if mode not in valuation.PRICE_MODES:
        mode = valuation.DEFAULT_MODE
    ids = [c.id for c in characters]

    # 一条 SQL 出每个角色的资产估值和条目数
    value_col = value_expr(mode)
    volume_col = Asset.quantity * func.coalesce(ItemType.volume, 0.0)
    agg_rows = db.execute(
        select(
            Asset.character_id,
            func.coalesce(func.sum(value_col), 0.0).label("value"),
            func.count().label("items"),
            func.coalesce(func.sum(volume_col), 0.0).label("volume"),
        )
        .select_from(Asset)
        .join(ItemType, ItemType.type_id == Asset.type_id, isouter=True)
        .where(Asset.character_id.in_(ids))
        .group_by(Asset.character_id)
    )
    agg = {row[0]: (float(row[1]), int(row[2]), float(row[3])) for row in agg_rows}

    wallets = {
        w.character_id: float(w.balance)
        for w in db.scalars(select(WalletBalance).where(WalletBalance.character_id.in_(ids)))
    }
    states: dict[int, list[TaskState]] = {cid: [] for cid in ids}
    for s in db.scalars(select(TaskState).where(TaskState.character_id.in_(ids))):
        states.setdefault(s.character_id, []).append(s)

    out = []
    for c in characters:
        asset_value, items, volume = agg.get(c.id, (0.0, 0, 0.0))
        wallet = wallets.get(c.id)
        task_states = states.get(c.id, [])
        errors = [s for s in task_states if s.status == "error"]
        last_run = max(
            (s.last_run for s in task_states if s.last_run), default=None
        )
        if c.invalid:
            health = "broken"
        elif errors:
            health = "degraded"
        else:
            health = "ok"
        out.append(
            {
                "character_id": c.id,
                "esi_id": c.character_id,
                "name": c.name,
                "corporation_name": c.corporation_name,
                "health": health,
                "invalid": c.invalid,
                "asset_value": asset_value,
                "asset_count": items,
                "volume": volume,
                "wallet": wallet,
                "net_worth": asset_value + (wallet or 0.0),
                "has_wallet": wallet is not None,
                "last_update": last_run,
                "missing_scopes": json.loads(c.missing_scopes or "[]"),
                "failed_tasks": [
                    {"task": s.task_type, "error": (s.error or "")[:160]} for s in errors
                ],
                "tasks": [
                    {
                        "task": s.task_type,
                        "status": s.status,
                        "last_run": s.last_run,
                        "next_update": s.next_update,
                        "error": (s.error or "")[:200] or None,
                    }
                    for s in sorted(task_states, key=lambda x: x.task_type)
                ],
            }
        )

    # 按净值降序，最值钱的排前面
    out.sort(key=lambda x: x["net_worth"], reverse=True)
    summary = {
        "total": len(out),
        "ok": sum(1 for x in out if x["health"] == "ok"),
        "degraded": sum(1 for x in out if x["health"] == "degraded"),
        "broken": sum(1 for x in out if x["health"] == "broken"),
        "net_worth": sum(x["net_worth"] for x in out),
        "asset_value": sum(x["asset_value"] for x in out),
        "wallet": sum((x["wallet"] or 0.0) for x in out),
        "asset_count": sum(x["asset_count"] for x in out),
    }
    return {"data": out, "summary": summary}