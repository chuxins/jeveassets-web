"""钱包与挂单接口。"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user, resolve_character_scope
from app.db import get_db, utcnow
from app.models import EntityName, ItemType, Location, MarketOrder, User, WalletBalance, WalletJournal
from app.services.esi.getters.wallet import (
    INTERNAL_TRANSFER_TYPES,
    REF_TYPE_ZH,
    journal_stats,
    orders_summary,
)

router = APIRouter(prefix="/api", tags=["wallet"])


@router.get("/wallet")
def wallet(
    character_id: int | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """各角色钱包余额 + 合计。没有授权时 `authorized=false`，前端提示重新授权。"""
    characters = resolve_character_scope(db, user, character_id)
    ids = [c.id for c in characters]
    if not ids:
        return {"data": {"total": 0.0, "characters": [], "authorized": False}}

    rows = {
        r.character_id: r
        for r in db.scalars(select(WalletBalance).where(WalletBalance.character_id.in_(ids)))
    }
    out = []
    total = 0.0
    for c in characters:
        row = rows.get(c.id)
        balance = float(row.balance) if row else None
        if balance is not None:
            total += balance
        out.append(
            {
                "character_id": c.id,
                "name": c.name,
                "balance": balance,
                "updated_at": row.updated_at if row else None,
            }
        )
    return {
        "data": {
            "total": total,
            "characters": out,
            "authorized": any(x["balance"] is not None for x in out),
        }
    }


@router.get("/orders")
def orders(
    character_id: int | None = None,
    is_buy: bool | None = None,
    page: int = 1,
    page_size: int = 50,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """挂单列表 + 概况。按剩余价值降序，买单/卖单可分别筛。"""
    characters = resolve_character_scope(db, user, character_id)
    ids = [c.id for c in characters]
    page = max(1, int(page or 1))
    page_size = min(500, max(1, int(page_size or 50)))
    if not ids:
        return {
            "data": [],
            "meta": {"total": 0, "page": page, "page_size": page_size},
            "summary": orders_summary(db, []),
        }

    stmt = select(MarketOrder).where(MarketOrder.character_id.in_(ids))
    if is_buy is not None:
        stmt = stmt.where(MarketOrder.is_buy_order.is_(is_buy))
    rows = list(db.scalars(stmt))
    total = len(rows)
    # 剩余价值 = 单价 × 剩余量，直接排序（这个量级几千条，内存排序够快）
    rows.sort(key=lambda o: o.price * (o.volume_remain or 0), reverse=True)
    page_rows = rows[(page - 1) * page_size : page * page_size]

    type_ids = {o.type_id for o in page_rows}
    loc_ids = {o.location_id for o in page_rows if o.location_id}
    types = {
        t.type_id: t
        for t in db.scalars(select(ItemType).where(ItemType.type_id.in_(list(type_ids) or [0])))
    }
    locs = {
        loc.location_id: loc
        for loc in db.scalars(
            select(Location).where(Location.location_id.in_(list(loc_ids) or [0]))
        )
    }

    data = []
    for o in page_rows:
        t = types.get(o.type_id)
        loc = locs.get(o.location_id)
        data.append(
            {
                "order_id": o.order_id,
                "type_id": o.type_id,
                "name": (t.name_zh or t.name) if t else f"Type #{o.type_id}",
                "location": (
                    zh_location_name_value(loc) if loc else f"未知地点 #{o.location_id}"
                ),
                "is_buy_order": o.is_buy_order,
                "price": o.price,
                "volume_total": o.volume_total,
                "volume_remain": o.volume_remain,
                "remaining_value": o.price * (o.volume_remain or 0),
                "issued": o.issued,
                "duration": o.duration,
                "escrow": o.escrow,
            }
        )

    return {
        "data": data,
        "meta": {"total": total, "page": page, "page_size": page_size},
        "summary": orders_summary(db, ids),
    }


def zh_location_name_value(loc: Location) -> str:
    return loc.name_zh or loc.name


@router.get("/wallet/journal")
def journal(
    character_id: int | None = None,
    days: int = 30,
    page: int = 1,
    page_size: int = 50,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """钱包流水：收入/支出/净额 + 按类型聚合 + 明细分页。

    **始终剔除本设备已登录角色之间**的相互转账（不再提供开关）：
    自己两个号倒钱、公司账户调拨这类内部腾挪不算经营收支，混进来会把收入和支出一起放大。

    注意「本设备」这三个字：`resolve_character_scope` 已经按设备过滤过了，
    所以 `own_esi_ids` 里只有这台设备看得到的角色。别的设备上的号转给你的钱，
    在这里算外部收入——那台设备的账本里看不到它们，这里也不该当内部腾挪。
    """
    characters = resolve_character_scope(db, user, character_id)
    ids = [c.id for c in characters]
    # 主键 → ESI id：判断「对手方是不是自己人」要用后者
    own_esi_ids = {c.id: c.character_id for c in characters}
    days = min(90, max(1, int(days or 30)))
    page = max(1, int(page or 1))
    page_size = min(500, max(1, int(page_size or 50)))
    if not ids:
        return {
            "data": [],
            "meta": {"total": 0, "page": page, "page_size": page_size},
            "stats": journal_stats(db, [], days, True, own_esi_ids),
        }

    since = utcnow() - timedelta(days=days)
    stmt = (
        select(WalletJournal)
        .where(WalletJournal.character_id.in_(ids), WalletJournal.date >= since)
        .order_by(WalletJournal.date.desc())
    )
    rows = list(db.scalars(stmt))

    # 精确剔除内部转账：只看「转账类 ref_type + 对手方是本设备角色」这一种组合。
    # 不能按类型一刀切——player_donation 既可能是自己小号倒钱，也可能是朋友转给你的真收入。
    own_esi = {c.character_id for c in characters}

    def is_internal(entry: WalletJournal) -> bool:
        if entry.ref_type not in INTERNAL_TRANSFER_TYPES:
            return False
        first, second = entry.first_party_id, entry.second_party_id
        if first in own_esi:
            return second in own_esi
        if second in own_esi:
            return first in own_esi
        return False

    internal_count = 0
    kept: list[WalletJournal] = []
    for entry in rows:
        if is_internal(entry):
            internal_count += 1
            continue
        kept.append(entry)
    rows = kept
    total = len(rows)
    page_rows = rows[(page - 1) * page_size : page * page_size]

    # 对手方名字：先查本地缓存表，查不到就留空（不去网络，接口要快）
    party_ids = set()
    for r in page_rows:
        if r.first_party_id:
            party_ids.add(int(r.first_party_id))
        if r.second_party_id:
            party_ids.add(int(r.second_party_id))
    names = {
        row.entity_id: row.name
        for row in (
            db.scalars(select(EntityName).where(EntityName.entity_id.in_(list(party_ids))))
            if party_ids
            else []
        )
    }
    # 判断哪一边是「对方」：流水里自己也可能出现在任一侧，
    # 直接按金额符号猜「来自/转给」会错（转出也显示成来自）
    own = {c.character_id for c in characters}

    def counterparty(entry: WalletJournal) -> tuple[str | None, str | None]:
        """返回 (对手方名字, 那一边是 first 还是 second)。"""
        first, second = entry.first_party_id, entry.second_party_id
        if first in own and second:
            return names.get(int(second)), "second"
        if second in own and first:
            return names.get(int(first)), "first"
        # 两边都不是自己（NPC、公司），按金额符号取有意义的那一侧
        if entry.amount >= 0:
            return names.get(int(first)) if first else None, "first"
        return names.get(int(second)) if second else None, "second"

    data = []
    for r in page_rows:
        other, side = counterparty(r)
        data.append(
            {
                "entry_id": r.entry_id,
                "date": r.date,
                "ref_type": r.ref_type,
                "label": REF_TYPE_ZH.get(r.ref_type, r.ref_type),
                "amount": r.amount,
                "balance": r.balance,
                "description": r.description,
                "tax": r.tax,
                "counterparty": other,
                "counterparty_side": side,
                "first_party": names.get(int(r.first_party_id)) if r.first_party_id else None,
                "second_party": names.get(int(r.second_party_id)) if r.second_party_id else None,
            }
        )
    return {
        "data": data,
        "meta": {"total": total, "page": page, "page_size": page_size},
        "stats": journal_stats(db, ids, days=days, exclude_transfers=True, own_esi_ids=own_esi_ids),
        # 让前端能说清「这次统计剔掉了多少笔内部转账」
        "excluded_internal": internal_count,
    }