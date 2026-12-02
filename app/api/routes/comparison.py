"""跨角色对比：同一台设备上的角色横向比。

回答的问题：「哪个号在囤货、哪个号在套现、谁的合同在赚钱」。

口径说明（重要）：
- 只看**本设备可见**的角色（角色按设备隔离）
- 资产估值走和资产页同一套价格（`price_scalar`），不会出现两处数字不一致
- 合同盈亏只统计**有物品明细**的合同，没估值的标出来，不硬算 0
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import current_user, user_characters
from app.db import get_db
from app.models import (
    Asset,
    CharacterSkill,
    Contract,
    ContractItem,
    ItemType,
    MarketOrder,
    User,
    WalletBalance,
    WalletJournal,
)
from app.services.assets_query import price_scalar
from app.services.esi.getters.contracts import ACTIVE_STATUSES

router = APIRouter(prefix="/api", tags=["comparison"])


@router.get("/comparison")
def comparison(
    mode: str = Query(default="sell_avg", description="估值口径"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """每个角色一行：净值、资产、现金、合同盈亏、技能点、挂单。"""
    characters = user_characters(db, user)
    if not characters:
        return {"data": [], "summary": {"count": 0}, "meta": {"mode": mode}}

    ids = [c.id for c in characters]

    # ---- 资产估值：一条聚合 SQL 算完所有角色，不做 N+1 ----
    unit = func.coalesce(price_scalar(mode), ItemType.base_price, 0.0)
    asset_rows = db.execute(
        select(
            Asset.character_id,
            func.coalesce(func.sum(Asset.quantity * unit), 0.0).label("value"),
            func.count().label("items"),
            func.coalesce(func.sum(Asset.quantity * func.coalesce(ItemType.volume, 0.0)), 0.0).label(
                "volume"
            ),
        )
        .select_from(Asset)
        .join(ItemType, ItemType.type_id == Asset.type_id, isouter=True)
        .where(Asset.character_id.in_(ids))
        .group_by(Asset.character_id)
    ).all()
    asset_map = {
        cid: {"value": float(v or 0), "items": int(n), "volume": float(vol or 0)}
        for cid, v, n, vol in asset_rows
    }

    # ---- 现金 ----
    wallet_map = {
        cid: float(balance or 0)
        for cid, balance in db.execute(
            select(WalletBalance.character_id, WalletBalance.balance).where(
                WalletBalance.character_id.in_(ids)
            )
        )
    }

    # ---- 近 30 天流水净额 ----
    from datetime import timedelta

    from app.db import utcnow

    since = utcnow() - timedelta(days=30)
    flow_map = {
        cid: float(net or 0)
        for cid, net in db.execute(
            select(
                WalletJournal.character_id, func.coalesce(func.sum(WalletJournal.amount), 0.0)
            )
            .where(WalletJournal.character_id.in_(ids), WalletJournal.date >= since)
            .group_by(WalletJournal.character_id)
        )
    }

    # ---- 合同盈亏（只算有物品明细的）----
    # 先算每个合同的物品价值
    item_value = (
        select(
            ContractItem.character_id.label("cid"),
            ContractItem.contract_id.label("kid"),
            func.coalesce(func.sum(ContractItem.quantity * unit), 0.0).label("value"),
        )
        .select_from(ContractItem)
        .join(ItemType, ItemType.type_id == ContractItem.type_id, isouter=True)
        .where(ContractItem.character_id.in_(ids), ContractItem.is_included.is_(True))
        .group_by(ContractItem.character_id, ContractItem.contract_id)
        .subquery()
    )
    contract_rows = db.execute(
        select(
            Contract.character_id,
            Contract.contract_id,
            Contract.price,
            Contract.status,
            Contract.issuer_id,
            Contract.acceptor_id,
            item_value.c.value,
        )
        .select_from(Contract)
        .join(
            item_value,
            (item_value.c.cid == Contract.character_id)
            & (item_value.c.kid == Contract.contract_id),
            isouter=True,
        )
        .where(Contract.character_id.in_(ids))
    ).all()

    esi_ids = {c.id: c.character_id for c in characters}
    pnl_map: dict[int, float] = {}
    valued_contracts: dict[int, int] = {}
    active_contracts: dict[int, int] = {}
    for cid, _kid, price, status, issuer_id, acceptor_id, value in contract_rows:
        if status in ACTIVE_STATUSES:
            active_contracts[cid] = active_contracts.get(cid, 0) + 1
        if not value or not price:
            continue
        own = esi_ids.get(cid)
        # 方向：我是发布方拿 price，我是承接方付 price
        net = (price - value) if issuer_id == own else (value - price)
        pnl_map[cid] = pnl_map.get(cid, 0.0) + net
        valued_contracts[cid] = valued_contracts.get(cid, 0) + 1

    # ---- 技能点 ----
    sp_map = {
        cid: int(sp or 0)
        for cid, sp in db.execute(
            select(
                CharacterSkill.character_id,
                func.coalesce(func.sum(CharacterSkill.skillpoints), 0),
            )
            .where(CharacterSkill.character_id.in_(ids))
            .group_by(CharacterSkill.character_id)
        )
    }

    # ---- 挂单 ----
    order_map: dict[int, dict[str, float]] = {}
    for cid, is_buy, total in db.execute(
        select(
            MarketOrder.character_id,
            MarketOrder.is_buy_order,
            func.coalesce(func.sum(MarketOrder.price * MarketOrder.volume_remain), 0.0),
        )
        .where(MarketOrder.character_id.in_(ids))
        .group_by(MarketOrder.character_id, MarketOrder.is_buy_order)
    ):
        slot = order_map.setdefault(cid, {"sell": 0.0, "buy": 0.0})
        slot["buy" if is_buy else "sell"] += float(total or 0)

    data = []
    for c in characters:
        asset = asset_map.get(c.id, {"value": 0.0, "items": 0, "volume": 0.0})
        cash = wallet_map.get(c.id)
        net_worth = asset["value"] + (cash or 0.0)
        orders = order_map.get(c.id, {"sell": 0.0, "buy": 0.0})
        data.append(
            {
                "character_id": c.id,
                "name": c.name,
                "esi_id": c.character_id,
                "invalid": c.invalid,
                "net_worth": net_worth,
                "asset_value": asset["value"],
                "asset_count": asset["items"],
                "volume": asset["volume"],
                "wallet": cash,
                "has_wallet": cash is not None,
                # 现金占比：越大越像「在套现」，越小越像「在囤货」
                "cash_ratio": (cash / net_worth) if (cash and net_worth) else None,
                "flow_30d": flow_map.get(c.id, 0.0),
                "contract_pnl": pnl_map.get(c.id),
                "contract_valued": valued_contracts.get(c.id, 0),
                "contract_active": active_contracts.get(c.id, 0),
                "skill_points": sp_map.get(c.id, 0),
                "order_sell": orders["sell"],
                "order_buy": orders["buy"],
            }
        )

    data.sort(key=lambda x: -x["net_worth"])
    ranked = [
        {"rank": i + 1, "character_id": d["character_id"], "name": d["name"]}
        for i, d in enumerate(data)
    ]

    total_net = sum(d["net_worth"] for d in data)
    total_asset = sum(d["asset_value"] for d in data)
    total_wallet = sum((d["wallet"] or 0.0) for d in data)
    total_pnl = sum(d["contract_pnl"] for d in data if d["contract_pnl"] is not None)

    return {
        "data": data,
        "ranked": ranked,
        "summary": {
            "count": len(data),
            "net_worth": total_net,
            "asset_value": total_asset,
            "wallet": total_wallet,
            "contract_pnl": total_pnl,
            "cash_ratio": (total_wallet / total_net) if total_net else None,
            # 最大的号占多少：集中度
            "top_share": (data[0]["net_worth"] / total_net) if total_net and data else None,
        },
        "meta": {"mode": mode},
    }