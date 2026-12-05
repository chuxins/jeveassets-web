"""钱包余额与市场挂单。

两个都是「有权限才有数据」的接口，没授权时返回 403，getter 里转成一句人话，
不要让整个作业失败——其他任务还得继续跑。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import utcnow
from app.models import Character, EntityName, MarketOrder, WalletBalance, WalletJournal
from app.services.esi.base_getter import BaseGetter
from app.services.esi.client import EsiClient, EsiAuthError, EsiError
from app.services.upsert import delete_missing, upsert

log = logging.getLogger(__name__)

ORDER_FIELDS = (
    "order_id",
    "type_id",
    "location_id",
    "region_id",
    "price",
    "volume_total",
    "volume_remain",
    "is_buy_order",
    "issued",
    "duration",
    "min_volume",
    "order_range",
    "escrow",
)


def _parse_time(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        text = str(raw).replace("Z", "+00:00")
        return datetime.fromisoformat(text).replace(tzinfo=None)
    except ValueError:
        return None


# 流水只留这么多天：ESI 一次给 2500 条，全留会越滚越大，90 天足够看趋势
JOURNAL_KEEP_DAYS = 90

# 常见交易类型的短说明（ESI 的 ref_type 是英文标识，展示层要中文）。
# 这份表是照真实账号的流水逐个补齐的，不是从文档抄的——每加一项都对应一次实际观察。
REF_TYPE_ZH = {
    # 市场
    "market_transaction": "市场交易",
    "market_escrow": "市场保证金",
    # ESI 现在用 brokers_fee（复数），早期数据里有单数写法，两个都留着
    "brokers_fee": "中介费",
    "broker_fee": "中介费",
    "transaction_tax": "交易税",
    # 合同
    "contract_price": "合同付款",
    "contract_price_payment": "合同收款",
    "contract_deposit": "合同押金",
    "contract_deposit_refund": "合同押金返还",
    "contract_collateral_refund": "合同押金返还",
    "contract_sales_tax": "合同交易税",
    "contract_brokers_fee": "合同中介费",
    "contract_reward_deposited": "合同赏金托管",
    # 战斗与收益
    "bounty_prizes": "赏金",
    "bounty_prize": "赏金",
    "ess_escrow_transfer": "ESS 储备金",
    "insurance": "保险赔付",
    # 任务与活动
    "agent_mission_reward": "任务奖励",
    "agent_mission_time_bonus_reward": "任务加时奖励",
    "mission_reward": "任务奖励",
    "freelance_jobs_reward": "自由职业奖励",
    "daily_goal_payouts": "每日目标奖励",
    "achievement_milestone_reward": "成就里程碑奖励",
    # 转账
    "player_donation": "角色转账",
    "player_trading": "玩家交易",
    "corporation_account_withdrawal": "公司提款",
    "corporation_account_deposit": "公司存款",
    # 费用
    "industry_job_tax": "工业税",
    "manufacturing": "制造",
    "researching_time": "研究时间费",
    "repair_bill": "维修费",
    "reprocessing_tax": "精炼税",
    "planetary_import_tax": "行星进口税",
    "planetary_export_tax": "行星出口税",
    "planetary_construction": "行星建造",
    "office_rental_fee": "办公室租金",
    "structure_gate_jump": "建筑跳跃费",
    "asset_safety_recovery_tax": "资产保险恢复税",
    "clone_activation": "克隆激活",
    "jump_clone_activation_fee": "远距克隆费",
    "jump_clone_installation_fee": "远距克隆安装费",
    "skill_purchase": "技能购买",
}


class WalletGetter(BaseGetter):
    task = "wallet"
    default_ttl = 300

    def fetch(self, client: EsiClient, character: Character) -> Any:
        return client.get(f"/characters/{character.character_id}/wallet/")[0]

    def convert(self, payload: Any, character: Character) -> list[dict[str, Any]]:
        return [{"character_id": character.id, "balance": float(payload or 0.0)}]

    def persist(self, db: Session, character: Character, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        row = rows[0]
        obj = db.get(WalletBalance, character.id)
        if obj is None:
            obj = WalletBalance(character_id=character.id)
            db.add(obj)
        obj.balance = row["balance"]
        obj.updated_at = utcnow()
        db.flush()
        return 1


def _resolve_parties(db: Session, ids: set[int]) -> dict[int, str]:
    """把流水里的对手方 id 解析成名字：先查本地缓存，缺的再打 /universe/names。

    失败不影响主流程——名字没有只是显示成 `#id`，流水本身该存还是存。
    """
    if not ids:
        return {}
    known = {
        row.entity_id: row.name
        for row in db.scalars(select(EntityName).where(EntityName.entity_id.in_(list(ids))))
    }
    missing = sorted(set(ids) - set(known))
    if not missing:
        return known

    from app.services.esi.getters.common import splittable_ids

    todo = splittable_ids(missing)
    if not todo:
        return known

    try:
        with EsiClient(db) as public:
            resolved = public.post("/universe/names/", todo)
    except EsiError as exc:
        log.warning("对手方名字解析失败(%s 个): %s", len(todo), exc)
        return known

    for entry in resolved or []:
        try:
            eid = int(entry["id"])
            name = str(entry.get("name") or "").strip()
        except (KeyError, TypeError, ValueError):
            continue
        if not name:
            continue
        known[eid] = name
        row = db.get(EntityName, eid)
        if row is None:
            db.add(EntityName(entity_id=eid, name=name, category=entry.get("category")))
        else:
            row.name = name
            row.category = entry.get("category")
            row.updated_at = utcnow()
    db.flush()
    return known


class JournalGetter(BaseGetter):
    """钱包流水：收入/支出/手续费/税，同 `esi-wallet.read_character_wallet.v1` scope。"""

    task = "journal"
    default_ttl = 900

    def fetch(self, client: EsiClient, character: Character) -> Any:
        # journal 是 2500 条一页，通常 1-2 页就够；上限 10 页防止历史账号拖太久
        return client.get_pages(f"/characters/{character.character_id}/wallet/journal/", max_pages=10)

    def convert(self, payload: Any, character: Character) -> list[dict[str, Any]]:
        rows = []
        cutoff = utcnow() - timedelta(days=JOURNAL_KEEP_DAYS)
        for entry in payload or []:
            if not isinstance(entry, dict) or "id" not in entry:
                continue
            when = _parse_time(entry.get("date"))
            if when is None or when < cutoff:
                continue
            rows.append(
                {
                    "character_id": character.id,
                    "entry_id": int(entry["id"]),
                    "date": when,
                    "ref_type": str(entry.get("ref_type") or ""),
                    "amount": float(entry.get("amount") or 0.0),
                    "balance": float(entry.get("balance") or 0.0),
                    "description": entry.get("description"),
                    "first_party_id": entry.get("first_party_id"),
                    "second_party_id": entry.get("second_party_id"),
                    "tax": float(entry.get("tax") or 0.0),
                    "tax_receiver_id": entry.get("tax_receiver_id"),
                    "updated_at": utcnow(),
                }
            )
        return rows

    def persist(self, db: Session, character: Character, rows: list[dict[str, Any]]) -> int:
        written = upsert(
            db,
            WalletJournal,
            rows,
            index_elements=["character_id", "entry_id"],
            update_fields=["date", "ref_type", "amount", "balance", "description", "tax", "updated_at"],
        )
        # 超期的清掉，别让流水表无限长
        cutoff = utcnow() - timedelta(days=JOURNAL_KEEP_DAYS)
        db.query(WalletJournal).filter(
            WalletJournal.character_id == character.id, WalletJournal.date < cutoff
        ).delete()
        db.commit()

        # 顺带把对手方名字解析了，界面上就能显示「谁转来的」而不是一串数字
        parties: set[int] = set()
        for row in rows:
            for key in ("first_party_id", "second_party_id"):
                value = row.get(key)
                if value:
                    parties.add(int(value))
        if parties:
            try:
                _resolve_parties(db, parties)
                db.commit()
            except Exception as exc:  # noqa: BLE001  名字是锦上添花
                db.rollback()
                log.warning("对手方名字解析异常：%s", exc)
        return written


# 内部调拨：小号搬钱、和公司账户之间来回挪。这些不是「赚到的钱」，
# 算收益时必须能排除，否则一个月「赚 180 亿」实际只是把钱从左口袋放到右口袋。
INTERNAL_TRANSFER_TYPES: frozenset[str] = frozenset(
    {
        "player_donation",
        "player_trading",
        "corporation_account_withdrawal",
        "corporation_account_deposit",
    }
)


def _counterparty(row: WalletJournal, own_esi_id: int | None) -> int | None:
    """这笔流水里「对方」的 id。

    我方可能是 first_party 也可能是 second_party，看它跟自己的 esi id 对得上哪个。
    两个都不是自己（数据异常）就返回 None，当作看不清对方是谁。
    """
    if own_esi_id is None:
        return None
    if row.first_party_id == own_esi_id:
        return row.second_party_id
    if row.second_party_id == own_esi_id:
        return row.first_party_id
    return None


def journal_stats(
    db: Session,
    character_ids: list[int],
    days: int = 30,
    # 默认就剔除内部转账：自己几个号之间倒钱不该算进经营收支
    exclude_transfers: bool = True,
    own_esi_ids: dict[int, int] | None = None,
) -> dict[str, Any]:
    """最近 N 天的收入 / 支出 / 净额，以及按类型聚合的 Top 条目。

    `exclude_transfers=True` 时，只剔除**对手方也是本设备角色**的转账。

    为什么不是「按类型一刀切」：`player_donation` 这种类型既可能是自己两个号
    之间倒钱，也可能是朋友给你转的——前者是内部腾挪，后者是真实收入，
    按类型全砍会把真实收入也算没。判据必须是**对手方是不是自己人**。

    `own_esi_ids` 是 `{角色主键: ESI character_id}`，由调用方按**当前设备可见
    的角色**构造。别的设备上的角色不算「自己人」——那台设备的账本里看不到它们，
    在这里也不该被当成内部转账。

    没有 `own_esi_ids` 时退回老行为（按类型全砍），保证 CLI 脚本和旧调用不炸。
    """
    if not character_ids:
        return {
            "days": days,
            "income": 0.0,
            "expense": 0.0,
            "net": 0.0,
            "by_type": [],
            "count": 0,
            "excluded_types": sorted(INTERNAL_TRANSFER_TYPES) if exclude_transfers else [],
            "excluded_count": 0,
        }
    since = utcnow() - timedelta(days=days)
    stmt = select(WalletJournal).where(
        WalletJournal.character_id.in_(character_ids), WalletJournal.date >= since
    )
    rows = list(db.scalars(stmt))

    excluded_count = 0
    if exclude_transfers:
        if own_esi_ids is None:
            # 老行为：不知道谁是「自己人」，只能按类型全砍
            rows = [r for r in rows if r.ref_type not in INTERNAL_TRANSFER_TYPES]
        else:
            self_ids = set(own_esi_ids.values())
            kept: list[WalletJournal] = []
            for r in rows:
                if r.ref_type not in INTERNAL_TRANSFER_TYPES:
                    kept.append(r)
                    continue
                other = _counterparty(r, own_esi_ids.get(r.character_id))
                # 对方是本设备的其他角色 → 内部腾挪，剔除
                # 对方是外人（或认不出来） → 真实收支，留下
                if other is not None and other in self_ids:
                    excluded_count += 1
                    continue
                kept.append(r)
            rows = kept

    income = sum(r.amount for r in rows if r.amount > 0)
    expense = sum(r.amount for r in rows if r.amount < 0)
    by_type: dict[str, dict[str, Any]] = {}
    for r in rows:
        slot = by_type.setdefault(
            r.ref_type,
            {"ref_type": r.ref_type, "label": REF_TYPE_ZH.get(r.ref_type, r.ref_type), "amount": 0.0, "count": 0},
        )
        slot["amount"] += r.amount
        slot["count"] += 1
    ranked = sorted(by_type.values(), key=lambda x: abs(x["amount"]), reverse=True)[:12]
    return {
        "days": days,
        "income": income,
        "expense": expense,
        "net": income + expense,
        "by_type": ranked,
        "count": len(rows),
        "excluded_types": sorted(INTERNAL_TRANSFER_TYPES) if exclude_transfers else [],
        "excluded_count": excluded_count,
    }


class MarketOrdersGetter(BaseGetter):
    task = "market_orders"
    default_ttl = 900

    def fetch(self, client: EsiClient, character: Character) -> Any:
        return client.get_pages(f"/characters/{character.character_id}/orders/")

    def convert(self, payload: Any, character: Character) -> list[dict[str, Any]]:
        rows = []
        for order in payload or []:
            if not isinstance(order, dict) or "order_id" not in order:
                continue
            rows.append(
                {
                    "character_id": character.id,
                    "order_id": int(order["order_id"]),
                    "type_id": int(order.get("type_id") or 0),
                    "location_id": int(order.get("location_id") or 0),
                    "region_id": int(order["region_id"]) if order.get("region_id") else None,
                    "price": float(order.get("price") or 0.0),
                    "volume_total": int(order.get("volume_total") or 0),
                    "volume_remain": int(order.get("volume_remain") or 0),
                    "is_buy_order": bool(order.get("is_buy_order", False)),
                    "issued": _parse_time(order.get("issued")),
                    "duration": int(order.get("duration") or 0),
                    "min_volume": int(order.get("min_volume") or 1),
                    "order_range": order.get("range"),
                    "escrow": float(order.get("escrow") or 0.0),
                }
            )
        return rows

    def persist(self, db: Session, character: Character, rows: list[dict[str, Any]]) -> int:
        for row in rows:
            row["updated_at"] = utcnow()
        written = upsert(
            db,
            MarketOrder,
            rows,
            index_elements=["character_id", "order_id"],
            update_fields=[*ORDER_FIELDS, "updated_at"],
        )
        keep = [row["order_id"] for row in rows]
        delete_missing(
            db, MarketOrder, MarketOrder.character_id == character.id, MarketOrder.order_id, keep
        )
        db.commit()
        return written


def orders_summary(db: Session, character_ids: list[int]) -> dict[str, Any]:
    """挂单概况：卖单压了多少货、买单锁了多少钱、快过期的有几个。"""
    if not character_ids:
        return {"count": 0, "sell": {}, "buy": {}, "expiring": []}

    orders = list(
        db.scalars(
            select(MarketOrder).where(MarketOrder.character_id.in_(character_ids))
        )
    )
    now = utcnow()
    sell = {"count": 0, "value": 0.0, "volume": 0}
    buy = {"count": 0, "value": 0.0, "escrow": 0.0, "volume": 0}
    expiring = []
    for o in orders:
        remain_value = o.price * (o.volume_remain or 0)
        if o.is_buy_order:
            buy["count"] += 1
            buy["value"] += remain_value
            buy["escrow"] += o.escrow or 0.0
            buy["volume"] += o.volume_remain or 0
        else:
            sell["count"] += 1
            sell["value"] += remain_value
            sell["volume"] += o.volume_remain or 0
        if o.issued and o.duration:
            ends = o.issued + timedelta(days=o.duration)
            days_left = (ends - now).days
            if days_left <= 2:
                expiring.append(
                    {
                        "order_id": o.order_id,
                        "type_id": o.type_id,
                        "is_buy_order": o.is_buy_order,
                        "days_left": days_left,
                        "volume_remain": o.volume_remain,
                        "price": o.price,
                    }
                )
    expiring.sort(key=lambda x: x["days_left"])
    return {
        "count": len(orders),
        "sell": sell,
        "buy": buy,
        "expiring": expiring[:20],
    }


__all__ = [
    "JOURNAL_KEEP_DAYS",
    "MarketOrdersGetter",
    "REF_TYPE_ZH",
    "WalletGetter",
    "JournalGetter",
    "journal_stats",
    "orders_summary",
]