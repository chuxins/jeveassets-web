"""合同接口：列表、概况、物品明细。"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import current_user, resolve_character_scope
from app.db import get_db
from app.models import Contract, ContractItem, EntityName, ItemType, User
from app.services.esi.getters.contracts import (
    ACTIVE_STATUSES,
    AVAILABILITY_TARGETED,
    CONTRACT_AVAILABILITY_ZH,
    CONTRACT_STATUS_ZH,
    CONTRACT_TYPE_ZH,
    contracts_summary,
    load_contract_items,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["contracts"])


def _name_map(db: Session, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    return {
        row.entity_id: row.name
        for row in db.scalars(select(EntityName).where(EntityName.entity_id.in_(list(ids))))
    }


def items_value_map(
    db: Session, character_ids: list[int], mode: str = "sell_avg"
) -> dict[tuple[int, int], float]:
    """每个合同里物品的市场总价值。

    单价口径复用资产的估值逻辑（`price_scalar`：custom > 市场价 > SDE 底价），
    所以合同估值和资产估值是同一套数，不会出现「同一个物品两处价格不一样」。
    """
    if not character_ids:
        return {}
    from app.models import ItemType
    from app.services.assets_query import price_scalar

    unit = func.coalesce(price_scalar(mode), ItemType.base_price, 0.0)
    rows = db.execute(
        select(
            ContractItem.character_id,
            ContractItem.contract_id,
            func.coalesce(func.sum(ContractItem.quantity * unit), 0.0).label("value"),
        )
        .select_from(ContractItem)
        .join(ItemType, ItemType.type_id == ContractItem.type_id, isouter=True)
        .where(ContractItem.character_id.in_(character_ids), ContractItem.is_included.is_(True))
        .group_by(ContractItem.character_id, ContractItem.contract_id)
    )
    return {(int(cid), int(kid)): float(val or 0.0) for cid, kid, val in rows if val}


def _role_of(contract: Contract, esi_character_id: int) -> str:
    """我是这份合同的发布方还是承接方。

    方向决定盈亏方向：发布方希望 `price > 物品价值`（卖出获利），
    承接方希望 `物品价值 > price`（买得便宜）。搞反了结论就是反的。
    """
    if contract.issuer_id == esi_character_id:
        return "issuer"
    if contract.acceptor_id == esi_character_id or contract.assignee_id == esi_character_id:
        return "acceptor"
    return "unknown"


@router.post("/contracts/load-items")
def load_items_bulk(
    character_id: int | None = None,
    limit: int = Query(default=40, ge=1, le=200, description="一次最多抓几份合同的物品"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """把还没抓过物品的合同批量补上（为估值做准备）。

    ESI 一个合同一次请求，所以这里限量——你点一次就补最多 40 份，
    点几次就补齐了。已经抓过的不会重复请求。
    """
    characters = resolve_character_scope(db, user, character_id)
    if not characters:
        return {"data": {"loaded": 0, "pending": 0}}

    loaded = 0
    pending = 0
    for character in characters:
        try:
            loaded += load_contract_items(db, character, limit=limit)
        except Exception as exc:  # noqa: BLE001  单个角色失败不影响其他
            log.warning("角色 %s 合同物品拉取失败：%s", character.name, exc)
        pending += int(
            db.scalar(
                select(func.count())
                .select_from(Contract)
                .where(
                    Contract.character_id == character.id,
                    Contract.items_loaded.is_(False),
                )
            )
            or 0
        )
    return {"data": {"loaded": loaded, "pending": pending}}


@router.get("/contracts")
def list_contracts(
    character_id: int | None = None,
    status: str | None = Query(default=None, description="按状态筛，如 outstanding,in_progress"),
    type: str | None = Query(default=None, description="按类型筛：item_exchange / auction / courier"),
    active_only: bool = Query(default=False, description="只看进行中"),
    page: int = 1,
    page_size: int = 50,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    characters = resolve_character_scope(db, user, character_id)
    ids = [c.id for c in characters]
    page = max(1, int(page or 1))
    page_size = min(200, max(1, int(page_size or 50)))
    if not ids:
        return {
            "data": [],
            "meta": {"total": 0, "page": page, "page_size": page_size},
            "summary": contracts_summary(db, []),
        }

    stmt = select(Contract).where(Contract.character_id.in_(ids))
    if active_only:
        stmt = stmt.where(Contract.status.in_(list(ACTIVE_STATUSES)))
    elif status:
        wanted = [s.strip() for s in status.split(",") if s.strip()]
        stmt = stmt.where(Contract.status.in_(wanted))
    if type:
        stmt = stmt.where(Contract.type == type)

    rows = list(db.scalars(stmt))
    # 进行中按到期时间升序（最急的在前），其余按发布倒序
    rows.sort(
        key=lambda c: (
            0 if c.status in ACTIVE_STATUSES else 1,
            c.date_expired or c.date_issued or c.updated_at,
        )
        if c.status in ACTIVE_STATUSES
        else (1, -(c.date_issued or c.updated_at).timestamp()),
    )
    total = len(rows)
    page_rows = rows[(page - 1) * page_size : page * page_size]

    party_ids = set()
    for c in page_rows:
        for pid in (c.issuer_id, c.assignee_id, c.acceptor_id):
            if pid:
                party_ids.add(int(pid))
    names = _name_map(db, party_ids)

    # 物品价值：只算已抓过明细的合同，没抓的标出来让前端提示「未估值」
    values = items_value_map(db, ids)
    esi_ids = {c.id: c.character_id for c in characters}

    data = []
    for c in page_rows:
        item_value = values.get((c.character_id, c.contract_id))
        role = _role_of(c, esi_ids.get(c.character_id, 0))

        # 「对方」= 相对于我 的对手方，不是创建人。
        # 我是发布方时对手方是接单人；我是承接方时对手方才是发布人。
        # 以前前端直接取 `issuer || acceptor`，自己发布的合同就显示成自己了。
        if role == "issuer":
            counterparty_id = c.acceptor_id
        elif role == "acceptor":
            counterparty_id = c.issuer_id
        else:
            # 认不出自己的角色（数据异常）→ 退回发布人，至少是个明确的名字
            counterparty_id = c.issuer_id
        counterparty = names.get(counterparty_id) if counterparty_id else None
        # 自己发布还没人接单时，对手方确实是空的——这时候该显示的是
        # 「发布给谁」（可用性），而不是一个空横线。
        # public → 公开；personal → 指定给 assignee；corporation/alliance → 内部范围。
        #
        # 注意用 `not counterparty_id` 而不是 `is None`：ESI 在合同没人接单时
        # 返回的 `acceptor_id` 是 **0** 而不是 null，`0 is None` 为 False，
        # 那样整个分支都进不来。
        audience = None
        audience_detail = None
        if not counterparty_id:
            raw_avail = (c.availability or "").strip()
            if raw_avail:
                audience = CONTRACT_AVAILABILITY_ZH.get(raw_avail, raw_avail)
                if raw_avail in AVAILABILITY_TARGETED and c.assignee_id:
                    # 指定合同：assignee_id 就是发布对象
                    target = names.get(c.assignee_id)
                    audience_detail = target or f"#{c.assignee_id}"
        # 名字解析不出来（EntityName 缺记录）时单独标一下，和「没人接单」区分开
        counterparty_missing = bool(counterparty_id) and counterparty is None

        # 盈亏方向：发布方拿到 price，承接方付出 price。
        # 物品价值拿不到（没抓明细 / 全是「要求对方提供」的物品）就不算，
        # 否则会把「没有交付物」误判成巨亏。
        net = None
        if item_value and c.price:
            net = (c.price - item_value) if role == "issuer" else (item_value - c.price)
        data.append(
            {
                "contract_id": c.contract_id,
                "character_id": c.character_id,
                "type": c.type,
                "type_label": CONTRACT_TYPE_ZH.get(c.type, c.type),
                "status": c.status,
                "status_label": CONTRACT_STATUS_ZH.get(c.status, c.status),
                "availability": c.availability,
                "price": c.price,
                "reward": c.reward,
                "collateral": c.collateral,
                "buyout": c.buyout,
                "volume": c.volume,
                "issuer": names.get(c.issuer_id) if c.issuer_id else None,
                "acceptor": names.get(c.acceptor_id) if c.acceptor_id else None,
                # 相对于我的对手方（前端「对方」列用这个）
                "counterparty": counterparty,
                "counterparty_missing": counterparty_missing,
                # 未接单时的「发布给谁」：公开 / 指定给某人 / 公司或联盟内部
                "audience": audience,
                "audience_detail": audience_detail,
                "for_corporation": c.for_corporation,
                "date_issued": c.date_issued,
                "date_expired": c.date_expired,
                "date_completed": c.date_completed,
                "days_to_complete": c.days_to_complete,
                "items_loaded": c.items_loaded,
                "items_value": item_value,
                "role": role,
                "net_gain": net,
                "active": c.status in ACTIVE_STATUSES,
            }
        )

    return {
        "data": data,
        "meta": {"total": total, "page": page, "page_size": page_size},
        "summary": contracts_summary(db, ids),
    }


@router.get("/contracts/{contract_id}/items")
def contract_items(
    contract_id: int,
    character_id: int | None = None,
    refresh: bool = Query(default=False, description="重新从 ESI 抓一次"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """合同里的物品。第一次访问会自动从 ESI 拉，之后走本地缓存。"""
    characters = resolve_character_scope(db, user, character_id)
    ids = [c.id for c in characters]
    if not ids:
        raise HTTPException(status_code=404, detail="没有可用角色")

    contract = db.scalar(
        select(Contract).where(
            Contract.contract_id == contract_id, Contract.character_id.in_(ids)
        )
    )
    if contract is None:
        raise HTTPException(status_code=404, detail="合同不存在")

    character = next(c for c in characters if c.id == contract.character_id)
    if refresh or not contract.items_loaded:
        try:
            load_contract_items(db, character, [contract_id])
        except Exception as exc:  # noqa: BLE001  取不到就返回空，不 500
            raise HTTPException(status_code=502, detail=f"从 ESI 拉取失败：{exc}") from exc
        db.refresh(contract)

    items = list(
        db.scalars(
            select(ContractItem).where(
                ContractItem.character_id == contract.character_id,
                ContractItem.contract_id == contract_id,
            )
        )
    )
    type_ids = {i.type_id for i in items}
    types = {
        t.type_id: t
        for t in db.scalars(select(ItemType).where(ItemType.type_id.in_(list(type_ids) or [0])))
    }

    # 单价口径和资产估值一致（custom > 市场价 > SDE 底价）
    from app.services.assets_query import price_scalar

    unit = func.coalesce(price_scalar("sell_avg"), ItemType.base_price, 0.0)
    unit_map = {
        int(tid): float(val or 0.0)
        for tid, val in db.execute(
            select(ItemType.type_id, unit).where(
                ItemType.type_id.in_(list(type_ids) or [0])
            )
        )
    }

    data = []
    for i in items:
        t = types.get(i.type_id)
        price = unit_map.get(i.type_id, 0.0)
        data.append(
            {
                "record_id": i.record_id,
                "type_id": i.type_id,
                "name": (t.name_zh or t.name) if t else f"Type #{i.type_id}",
                "quantity": i.quantity,
                "is_included": i.is_included,
                "volume": (t.volume if t else 0.0) * i.quantity,
                "unit_price": price,
                "value": price * i.quantity,
            }
        )
    data.sort(key=lambda x: (-x["value"], x["name"]))

    # 只把「卖方交付的物品」计入，要求的物品不是我付出的成本
    total_value = sum(x["value"] for x in data if x["is_included"])
    role = _role_of(contract, character.character_id)
    net = None
    if contract.price:
        net = (
            (contract.price - total_value)
            if role == "issuer"
            else (total_value - contract.price)
        )

    return {
        "data": data,
        "meta": {
            "contract_id": contract_id,
            "status": contract.status,
            "status_label": CONTRACT_STATUS_ZH.get(contract.status, contract.status),
            "type": contract.type,
            "type_label": CONTRACT_TYPE_ZH.get(contract.type, contract.type),
            "price": contract.price,
            "collateral": contract.collateral,
            "count": len(data),
            "items_value": total_value,
            "role": role,
            "net_gain": net,
        },
    }