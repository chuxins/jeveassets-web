"""「这件东西去哪了」：给变动明细的行找证据。

明细只告诉我们「少了 5 件」，说不出去向。这里按可得的数据源逐条找证据，
每条都标明置信度——**能证明的和只是同时在发生的，不能混为一谈**：

| 证据 | 可信 | 为什么 |
| --- | --- | --- |
| 合同 | 高 | `contract_items` 直接记了 type_id、数量和合同价 |
| 舰船损失 | 高 | KM 的 `victim.items` 记了装配清单 |
| 同账号内转移 | 中 | 另一个角色同期正好多了同样的东西，但不能证明是同一批 |
| 市场 | 低 | ESI 钱包流水**不带物品类型**，只能给出「同期有成交/有挂单」 |
| 保险 / 玩家交易 / 退单 | 低 | 同上，流水没有 type_id |

所以前端把低置信度标成「参考」，别让「同时发生」看起来像「原因就是它」。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.models import (
    AssetSnapshotItem,
    Character,
    Contract,
    ContractItem,
    ItemType,
    KillmailLoss,
    MarketOrder,
    WalletJournal,
)

# 这些 ref_type 说明「东西可能以某种方式出手了」，但流水不带物品类型
WEAK_REF_TYPES = {
    "market_transaction": "市场成交",
    "transaction_tax": "交易税",
    "contract_brokers_fee": "合同中介费",
    "insurance": "保险赔付",
    "player_trading": "玩家间交易",
    "player_donation": "玩家转账",
    "industry_job_tax": "工业作业",
    "manufacturing": "制造",
    "reprocessing": "化矿",
}


def _signal(kind: str, label: str, confidence: str, summary: str, details: Iterable[dict] | None = None) -> dict:
    return {
        "kind": kind,
        "label": label,
        "confidence": confidence,
        "summary": summary,
        "details": list(details or []),
    }


def _scope_users(db: Session, character_ids: list[int]) -> list[int]:
    if not character_ids:
        return []
    return sorted({
        int(uid) for (uid,) in db.execute(
            select(Character.user_id).where(Character.id.in_(character_ids))
        ) if uid is not None
    })


def _contract_signals(
    db: Session, character_ids: list[int], type_id: int, since: datetime, until: datetime
) -> list[dict]:
    """合同里明确列了这件东西：能直接对上数量与价格。"""
    if not character_ids:
        return []
    moment = func.coalesce(
        Contract.date_completed, Contract.date_accepted, Contract.date_issued
    )
    stmt = (
        select(Contract, ContractItem.quantity)
        .join(
            ContractItem,
            and_(
                ContractItem.contract_id == Contract.contract_id,
                ContractItem.character_id == Contract.character_id,
            ),
        )
        .where(
            ContractItem.type_id == type_id,
            ContractItem.is_included.is_(True),
            Contract.character_id.in_(character_ids),
            moment >= since - timedelta(days=1),
            moment <= until + timedelta(days=1),
        )
        .order_by(moment.desc())
        .limit(20)
    )
    owners = {
        int(cid): name
        for cid, name in db.execute(
            select(Character.id, Character.name).where(Character.id.in_(character_ids))
        )
    }
    details = []
    total_units = 0
    for contract, quantity in db.execute(stmt):
        quantity = int(quantity or 0)
        total_units += quantity
        # 发布方是「我」，说明这批东西是我交出去的；承接方是「我」，说明是我买进来的
        role = "issuer" if contract.issuer_id else "acceptor"
        details.append(
            {
                "text": (
                    f"合同 #{contract.contract_id} · {contract.status} · "
                    f"{quantity} 件 · 合同价 {float(contract.price or 0):,.0f} ISK"
                ),
                "meta": {
                    "character": owners.get(int(contract.character_id), ""),
                    "role": role,
                    "date": (contract.date_completed or contract.date_accepted or contract.date_issued or "").strftime(
                        "%Y-%m-%d %H:%M"
                    ) if (contract.date_completed or contract.date_accepted or contract.date_issued) else "",
                },
                "link": None,
            }
        )
    if not details:
        return []
    return [
        _signal(
            "contract",
            "合同",
            "高",
            f"{len(details)} 份合同直接列出了这件物品，合计 {total_units} 件",
            details,
        )
    ]


def _killmail_signals(
    db: Session, character_ids: list[int], type_id: int, since: datetime, until: datetime
) -> list[dict]:
    """KM：船本身，或船上的装配。"""
    if not character_ids:
        return []
    stmt = select(KillmailLoss).where(
        KillmailLoss.character_id.in_(character_ids),
        KillmailLoss.killed_at >= since - timedelta(days=1),
        KillmailLoss.killed_at <= until + timedelta(days=1),
    )
    details = []
    for loss in db.scalars(stmt):
        try:
            fitted = json.loads(loss.fitted_json or "[]")
        except ValueError:
            fitted = []
        as_ship = loss.ship_type_id == type_id
        fitted_qty = sum(
            int(item.get("quantity") or 0)
            for item in fitted
            if int(item.get("type_id") or 0) == type_id
        )
        if not as_ship and not fitted_qty:
            continue
        role = "被击毁的舰船本身" if as_ship else f"装在这条船上的 {fitted_qty} 件"
        details.append(
            {
                "text": f"KM #{loss.killmail_id} · {role} · {loss.killed_at:%Y-%m-%d %H:%M} Z",
                "meta": {"total_value": loss.total_value},
                "link": loss.url,
            }
        )
    if not details:
        return []
    return [_signal("killmail", "舰船损失", "高", f"{len(details)} 条 KM 涉及这件物品", details)]


def _transfer_signals(
    db: Session, character_ids: list[int], type_id: int, prev_day: datetime, cur_day: datetime
) -> list[dict]:
    """同账号别的角色同期正好多了同样的东西——像内部倒货，但证明不了。"""
    users = _scope_users(db, character_ids)
    if not users:
        return []
    others = list(
        db.scalars(
            select(Character).where(
                Character.user_id.in_(users), Character.id.notin_(character_ids or [0])
            )
        )
    )
    if not others:
        return []
    other_ids = [c.id for c in others]

    def total(day: datetime) -> dict[int, float]:
        rows = db.execute(
            select(AssetSnapshotItem.character_id, func.sum(AssetSnapshotItem.quantity))
            .where(
                AssetSnapshotItem.day == day,
                AssetSnapshotItem.mode == "sell_avg",
                AssetSnapshotItem.type_id == type_id,
                AssetSnapshotItem.character_id.in_(other_ids),
            )
            .group_by(AssetSnapshotItem.character_id)
        )
        return {int(cid): float(qty or 0) for cid, qty in rows}

    before, after = total(prev_day), total(cur_day)
    names = {c.id: c.name for c in others}
    details = []
    for cid in set(before) | set(after):
        delta = after.get(cid, 0.0) - before.get(cid, 0.0)
        if delta <= 0:
            continue
        details.append(
            {
                "text": f"{names.get(cid, cid)} 同期多了 {int(delta)} 件",
                "meta": {"delta": delta},
            }
        )
    if not details:
        return []
    return [
        _signal(
            "transfer",
            "同账号内其它角色",
            "中",
            "别的角色同时多了同样的物品，可能是内部转移（也可能是各自买卖）",
            details,
        )
    ]


def _market_signals(
    db: Session, character_ids: list[int], type_id: int, since: datetime, until: datetime
) -> list[dict]:
    """市场：流水不带物品类型，只能给「同期有成交」+「这件东西有挂单」。"""
    if not character_ids:
        return []
    deals = list(
        db.execute(
            select(WalletJournal.date, WalletJournal.amount)
            .where(
                WalletJournal.character_id.in_(character_ids),
                WalletJournal.ref_type == "market_transaction",
                WalletJournal.date >= since,
                WalletJournal.date <= until,
            )
            .order_by(WalletJournal.date.desc())
            .limit(10)
        )
    )
    orders = list(
        db.execute(
            select(MarketOrder.price, MarketOrder.volume_total, MarketOrder.volume_remain,
                   MarketOrder.is_buy_order, MarketOrder.location_id)
            .where(MarketOrder.character_id.in_(character_ids), MarketOrder.type_id == type_id)
            .limit(10)
        )
    )
    details = []
    if deals:
        gross = sum(float(amount or 0.0) for _, amount in deals)
        details.append(
            {
                "text": f"同期有 {len(deals)} 笔市场成交，合计 {gross:,.0f} ISK",
                "meta": {"note": "钱包流水不含物品类型，无法确认就是这件"},
            }
        )
    for price, volume, remain, is_buy, location in orders:
        side = "买单" if is_buy else "卖单"
        details.append(
            {
                "text": f"这件物品还有一个{side}：{float(price or 0):,.2f} ISK × 挂 {int(volume or 0)} / 剩 {int(remain or 0)}",
                "meta": {"location_id": int(location or 0)},
            }
        )
    if not details:
        return []
    return [_signal("market", "市场", "低", "市场流水与挂单只作参考，不能确定去向", details)]


def _weak_signals(
    db: Session, character_ids: list[int], since: datetime, until: datetime
) -> list[dict]:
    """保险赔付、玩家交易、工业这类：只在同期发生，无法对上具体物品。"""
    if not character_ids:
        return []
    ref_types = list(WEAK_REF_TYPES)
    rows = db.execute(
        select(WalletJournal.ref_type, func.count(), func.sum(WalletJournal.amount))
        .where(
            WalletJournal.character_id.in_(character_ids),
            WalletJournal.ref_type.in_(ref_types),
            WalletJournal.date >= since,
            WalletJournal.date <= until,
        )
        .group_by(WalletJournal.ref_type)
    )
    details = []
    for ref_type, count, amount in rows:
        if ref_type in ("market_transaction", "contract_brokers_fee", "transaction_tax"):
            continue  # 上面已经覆盖
        details.append(
            {
                "text": f"{WEAK_REF_TYPES.get(ref_type, ref_type)}：{int(count)} 笔，合计 {float(amount or 0):,.0f} ISK",
                "meta": {"ref_type": ref_type},
            }
        )
    if not details:
        return []
    return [
        _signal(
            "journal",
            "钱包流水（参考）",
            "低",
            "这些流水同期发生过，但都不带物品类型，不能据此认定去向",
            details,
        )
    ]


def explain_item(
    db: Session,
    character_ids: list[int],
    type_id: int,
    since: datetime,
    until: datetime,
) -> dict[str, Any]:
    """汇总这件物品的所有可得证据。"""
    name, category = db.execute(
        select(func.coalesce(ItemType.name_zh, ItemType.name), ItemType.category_name)
        .where(ItemType.type_id == type_id)
    ).first() or (f"Type #{type_id}", None)

    # 快照明细按「天」存，跨角色比对要用日键，不能用快照时刻
    prev_day = since.replace(hour=0, minute=0, second=0, microsecond=0)
    cur_day = until.replace(hour=0, minute=0, second=0, microsecond=0)
    signals: list[dict] = []
    signals += _killmail_signals(db, character_ids, type_id, since, until)
    signals += _contract_signals(db, character_ids, type_id, since, until)
    signals += _transfer_signals(db, character_ids, type_id, prev_day, cur_day)
    signals += _market_signals(db, character_ids, type_id, since, until)
    signals += _weak_signals(db, character_ids, since, until)

    order = {"高": 0, "中": 1, "低": 2}
    signals.sort(key=lambda s: order.get(s["confidence"], 3))
    return {
        "type_id": type_id,
        "name": str(name or f"Type #{type_id}"),
        "category": category,
        "since": since.strftime("%Y-%m-%d"),
        "until": until.strftime("%Y-%m-%d"),
        "signals": signals,
        "has_strong": any(s["confidence"] == "高" for s in signals),
    }


__all__ = ["explain_item"]
