"""资产变动明细与分品类对比（从 snapshot.py 拆出）。

回答「这几天东西到底变在哪」：按物品聚合数量与价格影响、合并舰船损失、
给出每个物品的变动原因。快照本身的生成/清理仍在 snapshot.py。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Sequence

from sqlalchemy import false, func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import utcnow
from app.models import AssetSnapshot, AssetSnapshotItem, Character, ItemType, Location
from app.services import killmail as km_service
from app.services import valuation
from app.services.i18n import zh_category

log = logging.getLogger(__name__)

def _movement_key(row: AssetSnapshotItem) -> tuple[int, int, int]:
    return (row.character_id, row.type_id, row.root_location_id)

def _kind_label(quantity_prev: int, quantity_cur: int) -> str:
    if quantity_prev == 0:
        return "新增"
    if quantity_cur == 0:
        return "清空"
    if quantity_cur > quantity_prev:
        return "数量增加"
    if quantity_cur < quantity_prev:
        return "数量减少"
    return "仅价格变化"

def _snapshot_moment(db: Session, day: datetime, mode: str, character_ids: Sequence[int]) -> datetime:
    """那个快照实际是什么时候记的；取不到就退回当天 00:00。"""
    stmt = select(func.max(AssetSnapshot.created_at)).where(
        AssetSnapshot.day == day, AssetSnapshot.mode == mode
    )
    if character_ids:
        stmt = stmt.where(AssetSnapshot.character_id.in_(list(character_ids)))
    moment = db.scalar(stmt)
    return moment if isinstance(moment, datetime) else day

def movement_window(
    db: Session, character_ids: Sequence[int] | None, mode: str
) -> tuple[datetime | None, datetime | None]:
    """变动明细比较的窗口：(上一次快照时刻, 这次快照时刻)。

    和 `movement()` 用的是同一套「最近两个有快照的日子」，取不到就返回 (None, None)，
    调用方据此给出「攒够两天再看」的提示，而不是拿今天凑数。
    """
    ids = list(character_ids or [])
    day_stmt = select(AssetSnapshot.day).where(AssetSnapshot.mode == mode)
    if ids:
        day_stmt = day_stmt.where(AssetSnapshot.character_id.in_(ids))
    days = list(
        db.scalars(day_stmt.group_by(AssetSnapshot.day).order_by(AssetSnapshot.day.desc()).limit(2))
    )
    if len(days) < 2:
        return None, None
    return (
        _snapshot_moment(db, days[1], mode, ids),
        _snapshot_moment(db, days[0], mode, ids),
    )

def _merge_ship_losses(
    db: Session,
    rows: list[dict[str, Any]],
    character_ids: list[int],
    mode: str,
    since: datetime,
    until: datetime,
) -> int:
    """把「被击毁的船 + 船上装配」合并成一行，并挂上 KM。

    只看数量减少的舰船行；KM 里的装配清单按 type_id 找同类负变动行（同一角色），
    把金额和数量搬进舰船行、原行删掉——**只是搬家，合计不变**，所以明细加总
    仍然等于卡片上的总额差。
    """
    ship_rows = [
        row for row in rows
        if row.get("category") == "Ship" and row["quantity_delta"] < 0
    ]
    if not ship_rows:
        return 0
    # 不传角色集合表示「全部角色」（脚本/调度器路径），这里从结果行反推，
    # 否则会把「没有角色过滤」误判成「没有角色」，合并永远不触发。
    if not character_ids:
        character_ids = sorted({row["character_id"] for row in rows})

    characters = list(db.scalars(select(Character).where(Character.id.in_(character_ids))))
    since_moment = _snapshot_moment(db, since, mode, character_ids)
    until_moment = _snapshot_moment(db, until, mode, character_ids)
    try:
        km_service.sync_losses(db, characters, since_moment, until_moment)
        losses = km_service.losses_in_window(db, character_ids, since_moment, until_moment)
    except Exception as exc:  # noqa: BLE001  取不到 KM 只是少个链接
        log.warning("KM 合并跳过：%s", exc)
        return 0

    used: set[int] = set()
    absorbed_ids: set[int] = set()
    merged = 0

    for ship in ship_rows:
        candidates = [
            loss for loss in losses
            if loss.character_id == ship["character_id"]
            and loss.ship_type_id == ship["type_id"]
            and loss.killmail_id not in used
        ]
        if not candidates:
            continue
        loss = candidates[0]
        used.add(loss.killmail_id)
        try:
            fitted = json.loads(loss.fitted_json or "[]")
        except ValueError:
            fitted = []

        moved_value = 0.0
        moved_units = 0
        for item in fitted:
            remaining = int(item.get("quantity") or 0)
            type_id = int(item.get("type_id") or 0)
            if remaining <= 0 or not type_id:
                continue
            for row in rows:
                if remaining <= 0:
                    break
                if row is ship or id(row) in absorbed_ids:
                    continue
                if row["character_id"] != ship["character_id"] or row["type_id"] != type_id:
                    continue
                # 只吸收同一地点的行：货柜/别处仓库里的同型装备不是这条船的装配
                if row.get("root_location_id") != ship.get("root_location_id"):
                    continue
                if row["quantity_delta"] >= 0:
                    continue
                capacity = abs(row["quantity_delta"])
                take = min(remaining, capacity)
                if take <= 0:
                    continue
                share = take / capacity
                part_delta = row["delta"] * share
                ship["delta"] += part_delta
                ship["value_prev"] += row["value_prev"] * share
                ship["value_cur"] += row["value_cur"] * share
                # 不动船的「数量」列：装备件数和船不是同一个计量单位，
                # 合并件数只会让「25→5」这种数字看起来像亏了 20 条船
                row["delta"] -= part_delta
                row["quantity_delta"] += take
                row["quantity_cur"] = row["quantity_prev"] + row["quantity_delta"]
                moved_value += part_delta
                moved_units += take
                remaining -= take
                if abs(row["quantity_delta"]) < 1e-9:
                    absorbed_ids.add(id(row))

        ship["killmail"] = {
            "id": loss.killmail_id,
            "url": loss.url,
            "time": loss.killed_at.isoformat(timespec="seconds"),
            "total_value": loss.total_value,
            "fitted_count": moved_units,
            "fitted_value": moved_value,
        }
        ship["fitted_value"] = moved_value
        ship["fitted_count"] = moved_units
        ship["kind"] = "舰船损失"
        merged += 1

    if absorbed_ids:
        rows[:] = [row for row in rows if id(row) not in absorbed_ids]
    return merged

def movement(
    db: Session,
    character_ids: Sequence[int] | None = None,
    mode: str | None = None,
    limit: int = 200,
    with_killmails: bool | None = None,
) -> dict[str, Any]:
    """【较上次】卡片点开后看到的明细：哪几件东西让资产变了多少。

    比较的两天与 `_change()` 完全一致（最近两个有快照的日子），否则卡片上的
    「+128 亿」会和明细加总对不上，用户只会以为哪边算错了。

    变动拆成两段，相加等于总额差：

        delta = (qty_cur - qty_prev) * unit_prev + (unit_cur - unit_prev) * qty_cur
                └──── 数量影响 ────┘            └──── 价格影响 ────┘
    """
    mode = mode or valuation.DEFAULT_MODE
    limit = max(1, min(2000, int(limit or 200)))
    ids = [int(i) for i in character_ids] if character_ids else []
    no_scope = character_ids is not None and not ids

    day_stmt = select(AssetSnapshot.day).where(AssetSnapshot.mode == mode)
    if no_scope:
        day_stmt = day_stmt.where(false())
    if ids:
        day_stmt = day_stmt.where(AssetSnapshot.character_id.in_(ids))
    days = list(
        db.scalars(day_stmt.group_by(AssetSnapshot.day).order_by(AssetSnapshot.day.desc()).limit(2))
    )

    result: dict[str, Any] = {
        "mode": mode,
        "since": days[1].strftime("%Y-%m-%d") if len(days) > 1 else None,
        "until": days[0].strftime("%Y-%m-%d") if days else None,
        "rows": [],
        "price_only_rows": [],
        "row_count": 0,
        "price_only_count": 0,
        "limit": limit,
        "detail_available": False,
        "note": None,
        "totals": {},
    }
    if len(days) < 2:
        result["note"] = "至少要有两天快照才能比较。点「记一笔」攒够两天再看。"
        return result

    cur_day, prev_day = days[0], days[1]

    def load(day: datetime) -> dict[tuple[int, int, int], AssetSnapshotItem]:
        stmt = select(AssetSnapshotItem).where(
            AssetSnapshotItem.day == day, AssetSnapshotItem.mode == mode
        )
        if ids:
            stmt = stmt.where(AssetSnapshotItem.character_id.in_(ids))
        return {_movement_key(row): row for row in db.scalars(stmt)}

    cur, prev = load(cur_day), load(prev_day)
    # **两天都得有明细**才能算差异。只有一天有的话，另一边全被当成 0，
    # 结果是「整库都是新增 / 全部被清空」——数字看着像真的，其实全错。
    if not cur or not prev:
        missing = [
            day.strftime("%Y-%m-%d")
            for day, rows in ((prev_day, prev), (cur_day, cur))
            if not rows
        ]
        result["note"] = (
            f"{'、'.join(missing)} 的快照没有物品明细（明细从该功能上线后才开始记录），"
            "缺锚点就没法算差异。等这两天都有明细后再看。"
        )
        return result
    result["detail_available"] = True

    keys = set(cur) | set(prev)
    type_ids = {key[1] for key in keys}
    location_ids = {key[2] for key in keys} - {0}
    character_ids_involved = {key[0] for key in keys}

    names: dict[int, tuple[str, str | None]] = {}
    if type_ids:
        for type_id, name, category in db.execute(
            select(
                ItemType.type_id,
                func.coalesce(ItemType.name_zh, ItemType.name),
                ItemType.category_name,
            ).where(ItemType.type_id.in_(type_ids))
        ):
            names[int(type_id)] = (str(name or f"Type #{type_id}"), category)

    places: dict[int, str] = {}
    if location_ids:
        for location_id, name in db.execute(
            select(
                Location.location_id,
                func.coalesce(func.nullif(Location.name_zh, ""), Location.name),
            ).where(Location.location_id.in_(location_ids))
        ):
            if name:
                places[int(location_id)] = str(name)

    owners = {
        int(row.id): row.name
        for row in db.scalars(select(Character).where(Character.id.in_(character_ids_involved)))
    }

    rows: list[dict[str, Any]] = []
    for key in keys:
        character_id, type_id, location_id = key
        before, after = prev.get(key), cur.get(key)
        quantity_prev = int(before.quantity) if before else 0
        quantity_cur = int(after.quantity) if after else 0
        value_prev = float(before.value) if before else 0.0
        value_cur = float(after.value) if after else 0.0
        delta = value_cur - value_prev
        unit_prev = value_prev / quantity_prev if quantity_prev else 0.0
        unit_cur = value_cur / quantity_cur if quantity_cur else 0.0
        quantity_effect = (quantity_cur - quantity_prev) * unit_prev
        # 用减法取价格影响，保证「数量影响 + 价格影响」严格等于总额差
        price_effect = delta - quantity_effect
        if not delta and quantity_cur == quantity_prev:
            continue
        name, category = names.get(type_id, (f"Type #{type_id}", None))
        rows.append(
            {
                "character_id": character_id,
                "owner": owners.get(character_id, ""),
                "type_id": type_id,
                "name": name,
                "category": category,
                "category_label": zh_category(category),
                "root_location_id": location_id,
                "location": places.get(location_id) or (
                    f"地点 #{location_id}" if location_id else "未知地点"
                ),
                "quantity_prev": quantity_prev,
                "quantity_cur": quantity_cur,
                "quantity_delta": quantity_cur - quantity_prev,
                "unit_price_prev": unit_prev,
                "unit_price_cur": unit_cur,
                "value_prev": value_prev,
                "value_cur": value_cur,
                "delta": delta,
                "quantity_effect": quantity_effect,
                "price_effect": price_effect,
                "kind": _kind_label(quantity_prev, quantity_cur),
            }
        )

    # 舰船损失：把这条船的装配并进船的损失行，并挂 KM 链接
    if with_killmails is None:
        with_killmails = settings.killmail_enabled
    if with_killmails:
        merged = _merge_ship_losses(db, rows, character_ids=ids, mode=mode, since=prev_day, until=cur_day)
        if merged:
            result["killmail_merged"] = merged

    rows.sort(key=lambda row: (abs(row["delta"]), abs(row["quantity_delta"])), reverse=True)

    # 「仅价格变化」单独一栏：持仓没动、只是行情变了，默认不该抢走注意力。
    # 金额合计仍按**全部**行统计，所以折叠与否都不影响和卡片对账。
    quantity_rows = [row for row in rows if row["kind"] != "仅价格变化"]
    price_only_rows = [row for row in rows if row["kind"] == "仅价格变化"]
    result["row_count"] = len(rows)
    result["price_only_count"] = len(price_only_rows)
    result["rows"] = quantity_rows[:limit]
    result["price_only_rows"] = price_only_rows[:limit]

    def wallet_total(day: datetime) -> float | None:
        stmt = select(func.sum(AssetSnapshot.wallet_balance), func.count(AssetSnapshot.wallet_balance)).where(
            AssetSnapshot.day == day, AssetSnapshot.mode == mode
        )
        if ids:
            stmt = stmt.where(AssetSnapshot.character_id.in_(ids))
        total, count = db.execute(stmt).one()
        return float(total) if count else None

    wallet_prev, wallet_cur = wallet_total(prev_day), wallet_total(cur_day)
    result["totals"] = {
        "value_prev": sum(row["value_prev"] for row in rows),
        "value_cur": sum(row["value_cur"] for row in rows),
        "delta": sum(row["delta"] for row in rows),
        "quantity_effect": sum(row["quantity_effect"] for row in rows),
        "price_effect": sum(row["price_effect"] for row in rows),
        "wallet_prev": wallet_prev,
        "wallet_cur": wallet_cur,
        "wallet_delta": (
            wallet_cur - wallet_prev if wallet_prev is not None and wallet_cur is not None else None
        ),
    }
    return result

def category_delta(
    db: Session,
    character_ids: Sequence[int] | None = None,
    mode: str | None = None,
) -> list[dict[str, Any]]:
    """分品类对比最近两天，看哪个品类涨得最多。"""
    mode = mode or valuation.DEFAULT_MODE
    if character_ids is not None and not list(character_ids):
        return []
    stmt = (
        select(AssetSnapshot)
        .where(AssetSnapshot.mode == mode)
        .order_by(AssetSnapshot.day.desc())
        .limit(len(character_ids) * 2 if character_ids else 200)
    )
    if character_ids:
        stmt = stmt.where(AssetSnapshot.character_id.in_(list(character_ids)))
    snaps = list(db.scalars(stmt))
    if not snaps:
        return []

    days = sorted({s.day for s in snaps}, reverse=True)[:2]
    if len(days) < 2:
        return []
    cur_day, prev_day = days[0], days[1]

    def collect(target: datetime) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for s in snaps:
            if s.day != target:
                continue
            try:
                items = json.loads(s.by_category_json or "[]")
            except ValueError:
                continue
            for item in items:
                key = item.get("key") or "Unknown"
                slot = out.setdefault(
                    key,
                    {"key": key, "label": item.get("label") or key, "value": 0.0},
                )
                slot["value"] += float(item.get("value") or 0.0)
        return out

    before = collect(prev_day)
    after = collect(cur_day)
    rows = []
    for key in set(before) | set(after):
        cur = after.get(key, {}).get("value", 0.0)
        prev = before.get(key, {}).get("value", 0.0)
        rows.append(
            {
                "key": key,
                "label": (after.get(key) or before.get(key) or {}).get("label") or key,
                "current": cur,
                "previous": prev,
                "delta": cur - prev,
                "percent": ((cur - prev) / prev * 100.0) if prev else None,
            }
        )
    rows.sort(key=lambda r: abs(r["delta"]), reverse=True)
    return rows


__all__ = [
    "SnapshotResult",
    "category_delta",
    "movement",
    "movement_window",
    "day_key",
    "history",
    "take",
]
