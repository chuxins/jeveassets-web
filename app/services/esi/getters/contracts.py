"""合同抓取：个人合同 + 公司合同。

商人的钱主要走合同——流水里 `contract_price` 一笔就是几亿，资产表完全看不到这部分。
ESI 的合同接口是**全量返回**（不按时间过滤），所以每次都要重新比对一遍。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db import utcnow
from app.models import Character, Contract, ContractItem
from app.services.esi.base_getter import BaseGetter
from app.services.esi.client import EsiAuthError, EsiClient, EsiError
from app.services.upsert import delete_missing, upsert

log = logging.getLogger(__name__)

CONTRACT_FIELDS = (
    "type",
    "status",
    "availability",
    "price",
    "reward",
    "collateral",
    "buyout",
    "volume",
    "issuer_id",
    "issuer_corporation_id",
    "assignee_id",
    "acceptor_id",
    "for_corporation",
    "date_issued",
    "date_expired",
    "date_accepted",
    "date_completed",
    "days_to_complete",
    "start_location_id",
    "end_location_id",
)

# 还在进行中的状态：押金被占、可能快到期，界面上要重点看
ACTIVE_STATUSES = frozenset({"outstanding", "in_progress"})

CONTRACT_TYPE_ZH = {
    "item_exchange": "物品交易",
    "auction": "拍卖",
    "courier": "运输",
    "loan": "贷款",
    "unknown": "未知",
}

CONTRACT_STATUS_ZH = {
    "outstanding": "待接单",
    "in_progress": "进行中",
    "finished": "已完成",
    "finished_issuer": "已完成（发布方）",
    "finished_contractor": "已完成（承接方）",
    "cancelled": "已取消",
    "rejected": "已拒绝",
    "failed": "已失败",
    "deleted": "已删除",
    "reversed": "已撤销",
}

# 合同的「可用性」：谁有权接这份合同。
# 自己发布但还没人接单时，「对方」不适用——这时候该显示的是「发布给谁」。
#
# ESI 实际返回的枚举是 `personal`（不是 `private`），早先按 private 写导致全部匹配不上。
# 两个都留着：万一哪天 EVE 改了，或者老数据里存过别的写法。
CONTRACT_AVAILABILITY_ZH = {
    "public": "公开发布",
    "personal": "指定",
    "private": "指定",
    "corporation": "公司内部",
    "alliance": "联盟内部",
}

# 这些可用性下，`assignee_id` 才指向具体某个人
AVAILABILITY_TARGETED = frozenset({"personal", "private"})


def _parse_time(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


class ContractsGetter(BaseGetter):
    task = "contracts"
    default_ttl = 1800

    def fetch(self, client: EsiClient, character: Character) -> Any:
        return client.get_pages(f"/characters/{character.character_id}/contracts/")

    def convert(self, payload: Any, character: Character) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for item in payload or []:
            if not isinstance(item, dict) or "contract_id" not in item:
                continue
            rows.append(
                {
                    "character_id": character.id,
                    "contract_id": int(item["contract_id"]),
                    "type": str(item.get("type") or ""),
                    "status": str(item.get("status") or ""),
                    "availability": item.get("availability"),
                    "price": float(item.get("price") or 0.0),
                    "reward": float(item.get("reward") or 0.0),
                    "collateral": float(item.get("collateral") or 0.0),
                    "buyout": float(item.get("buyout") or 0.0),
                    "volume": float(item.get("volume") or 0.0),
                    "issuer_id": item.get("issuer_id"),
                    "issuer_corporation_id": item.get("issuer_corporation_id"),
                    "assignee_id": item.get("assignee_id"),
                    "acceptor_id": item.get("acceptor_id"),
                    "for_corporation": bool(item.get("for_corporation", False)),
                    "date_issued": _parse_time(item.get("date_issued")),
                    "date_expired": _parse_time(item.get("date_expired")),
                    "date_accepted": _parse_time(item.get("date_accepted")),
                    "date_completed": _parse_time(item.get("date_completed")),
                    "days_to_complete": int(item.get("days_to_complete") or 0),
                    "start_location_id": item.get("start_location_id"),
                    "end_location_id": item.get("end_location_id"),
                    "updated_at": utcnow(),
                }
            )
        return rows

    def persist(self, db: Session, character: Character, rows: list[dict[str, Any]]) -> int:
        if not rows:
            # 一个合同都没有也是合法状态，把旧的清掉
            db.query(Contract).filter(Contract.character_id == character.id).delete()
            db.commit()
            return 0

        written = upsert(
            db,
            Contract,
            rows,
            index_elements=["character_id", "contract_id"],
            update_fields=[*CONTRACT_FIELDS, "updated_at"],
        )
        keep = [row["contract_id"] for row in rows]
        delete_missing(
            db, Contract, Contract.character_id == character.id, Contract.contract_id, keep
        )
        db.commit()
        return written


def load_contract_items(
    db: Session, character: Character, contract_ids: list[int] | None = None, limit: int = 40
) -> int:
    """按需抓合同里的物品明细。

    ESI 没有批量接口，一个合同一次请求，所以不放进自动任务——只在你点开某个合同时抓。
    `limit` 防手滑一次点太多。
    """
    stmt = select(Contract).where(
        Contract.character_id == character.id, Contract.items_loaded.is_(False)
    )
    if contract_ids:
        stmt = stmt.where(Contract.contract_id.in_(contract_ids))
    contracts = list(db.scalars(stmt.limit(limit)))
    if not contracts:
        return 0

    total = 0
    with EsiClient(db, character) as client:
        for c in contracts:
            try:
                payload, _ = client.get(
                    f"/characters/{character.character_id}/contracts/{c.contract_id}/items/"
                )
            except (EsiError, EsiAuthError) as exc:
                # 单个合同取不到（已删除、无权限）不该中断整批
                log.info("合同 %s 物品取不到：%s", c.contract_id, exc)
                continue
            rows = []
            for idx, item in enumerate(payload or []):
                if not isinstance(item, dict):
                    continue
                rows.append(
                    {
                        "character_id": character.id,
                        "contract_id": c.contract_id,
                        "record_id": int(item.get("record_id") or idx),
                        "type_id": int(item.get("type_id") or 0),
                        "quantity": int(item.get("quantity") or 1),
                        "is_included": bool(item.get("is_included", True)),
                    }
                )
            db.query(ContractItem).filter(
                ContractItem.character_id == character.id,
                ContractItem.contract_id == c.contract_id,
            ).delete()
            for row in rows:
                db.add(ContractItem(**row))
            c.items_loaded = True
            total += len(rows)
    db.commit()
    return total


def contracts_summary(db: Session, character_ids: list[int]) -> dict[str, Any]:
    if not character_ids:
        return {"count": 0, "active": 0, "by_status": [], "by_type": [], "expiring": [], "collateral": 0.0}

    rows = list(db.scalars(select(Contract).where(Contract.character_id.in_(character_ids))))
    now = utcnow()
    by_status: dict[str, int] = {}
    by_type: dict[str, dict[str, Any]] = {}
    collateral = 0.0
    active = 0
    expiring: list[dict[str, Any]] = []

    for c in rows:
        by_status[c.status] = by_status.get(c.status, 0) + 1
        slot = by_type.setdefault(
            c.type,
            {
                "type": c.type,
                "label": CONTRACT_TYPE_ZH.get(c.type, c.type),
                "count": 0,
                "value": 0.0,
            },
        )
        slot["count"] += 1
        slot["value"] += c.price or 0.0

        if c.status in ACTIVE_STATUSES:
            active += 1
            collateral += c.collateral or 0.0
            if c.date_expired:
                hours_left = (c.date_expired - now).total_seconds() / 3600
                if hours_left <= 48:
                    expiring.append(
                        {
                            "contract_id": c.contract_id,
                            "type": c.type,
                            "status": c.status,
                            "price": c.price,
                            "hours_left": round(hours_left, 1),
                            "date_expired": c.date_expired,
                        }
                    )
    expiring.sort(key=lambda x: x["hours_left"])

    return {
        "count": len(rows),
        "active": active,
        "collateral": collateral,
        "by_status": [
            {"status": k, "label": CONTRACT_STATUS_ZH.get(k, k), "count": v}
            for k, v in sorted(by_status.items(), key=lambda kv: -kv[1])
        ],
        "by_type": sorted(by_type.values(), key=lambda x: -x["count"]),
        "expiring": expiring[:20],
    }


__all__ = [
    "ACTIVE_STATUSES",
    "AVAILABILITY_TARGETED",
    "CONTRACT_AVAILABILITY_ZH",
    "CONTRACT_STATUS_ZH",
    "CONTRACT_TYPE_ZH",
    "ContractsGetter",
    "contracts_summary",
    "load_contract_items",
]