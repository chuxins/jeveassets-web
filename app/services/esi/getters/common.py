"""getter 共用工具：ID→名称解析、分块请求。

对应上游 io/esi/EsiNameGetter + io/shared/AbstractGetter.addItemIDs。
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ItemType, Location
from app.services.esi.client import EsiClient, EsiError

log = logging.getLogger(__name__)

NAMES_CHUNK = 500  # ESI /universe/names 上限 1000，留一半余量；单批越小越不容易被一个坏 id 拖死
# POST /universe/names 只接受 int32 id。容器物品的 item_id 是 64 位大数（如 1056174856544），
# 塞进去会被整批 400，所以先按范围滤掉。
INT32_MAX = 2**31 - 1
# 1e12 以上基本是建筑（structure）的 id；这批要单独走 /universe/structures/{id}
STRUCTURE_MIN_ID = 1_000_000_000_000
KIND_BY_CATEGORY = {
    "station": "station",
    "structure": "structure",
    "solar_system": "system",
    "system": "system",
    "constellation": "constellation",
    "region": "region",
    "inventory_type": "item",
}


def splittable_ids(ids: set[int] | list[int]) -> list[int]:
    """留下 /universe/names 能接受的 id（正整数且不超过 int32）。"""
    out: list[int] = []
    for raw in ids:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 < value <= INT32_MAX:
            out.append(value)
    return out


def resolve_structures(
    db: Session, client: EsiClient, ids: list[int]
) -> dict[int, dict[str, Any]]:
    """按 /universe/structures/{id} 解析建筑名。

    必须带角色 token（公共端点查不了建筑），且角色要在该建筑里有资产才有权限。
    ESI 有时会把「建筑个人机库里的物品」的 location_type 错标成 `item`，
    所以只要 id 落在建筑范围就试一把，不要把 location_type 当成判据。
    """
    out: dict[int, dict[str, Any]] = {}
    for location_id in ids:
        try:
            payload, _ = client.get(f"/universe/structures/{location_id}/", {"language": "zh"})
        except EsiError as exc:
            # 403/404 很常见：角色在那栋建筑里没船、或者建筑已拆
            log.debug("建筑 %s 名字取不到：%s", location_id, exc)
            continue
        if not isinstance(payload, dict):
            continue
        name = str(payload.get("name") or "").strip()
        if not name:
            continue
        out[location_id] = {
            "name": name,
            "system_id": payload.get("solar_system_id"),
        }
    return out


def resolve_names(db: Session, client: EsiClient, ids: list[int]) -> dict[int, dict[str, Any]]:
    """POST /universe/names/ 批量解析；失败只记日志，不阻断主流程。"""
    out: dict[int, dict[str, Any]] = {}
    safe = splittable_ids(ids)
    dropped = len({int(i) for i in ids if i}) - len(safe)
    if dropped:
        log.debug("names 跳过 %s 个超出 int32 的 id（多半是容器 item_id）", dropped)

    for start in range(0, len(safe), NAMES_CHUNK):
        chunk = safe[start : start + NAMES_CHUNK]
        try:
            payload = client.post("/universe/names/", chunk)
        except EsiError as exc:
            # 一次 400 往往是夹了一个非法 id；二分下去把好的救回来
            if len(chunk) > 1:
                mid = len(chunk) // 2
                out.update(resolve_names(db, client, chunk[:mid]))
                out.update(resolve_names(db, client, chunk[mid:]))
                continue
            log.warning("names 解析失败(%s): %s", chunk, exc)
            continue
        for entry in payload or []:
            try:
                out[int(entry["id"])] = {
                    "name": entry.get("name") or "",
                    "category": entry.get("category") or "",
                }
            except (KeyError, TypeError, ValueError):
                continue
    return out


def _known_ids(db: Session, column, ids: set[int], chunk: int = 800) -> set[int]:
    """分块查「库里已有哪些 id」——一次性 IN 几千个会顶到 SQLite 变量上限。"""
    known: set[int] = set()
    targets = sorted(ids)
    for start in range(0, len(targets), chunk):
        part = targets[start : start + chunk]
        known.update(v for (v,) in db.execute(select(column).where(column.in_(part))))
    return known


def ensure_item_types(db: Session, client: EsiClient, type_ids: set[int]) -> dict[int, str]:
    """补齐库里缺失的物品类型（只拿到名字，体积/分类等由 SDE 负责）。"""
    if not type_ids:
        return {}
    type_ids = set(splittable_ids(type_ids))
    if not type_ids:
        return {}
    known = _known_ids(db, ItemType.type_id, type_ids)
    missing = sorted(type_ids - known)
    if not missing:
        return {}
    resolved = resolve_names(db, client, missing)
    added: dict[int, str] = {}
    for type_id in missing:
        entry = resolved.get(type_id)
        if not entry:
            continue
        db.add(
            ItemType(
                type_id=type_id,
                name=entry["name"] or f"Type #{type_id}",
                group_name=None,
                category_name=None,
                volume=0.0,
                packaged_volume=0.0,
                base_price=0.0,
                meta_level=0,
                tech=None,
                market_group=None,
                portion_size=1,
            )
        )
        added[type_id] = entry["name"]
    db.flush()
    return added


def ensure_locations(db: Session, client: EsiClient, location_ids: set[int]) -> dict[int, str]:
    """补齐库里缺失的地点（空间站/建筑/星系）。

    两段式：
      1. int32 范围内的 id 走 `/universe/names`；
      2. 1e12 以上的走 `/universe/structures/{id}`（要角色 token）。
    注意不要用 `location_type` 判断——ESI 会把建筑个人机库里的物品标成 `item`，
    照那个过滤会把整栋建筑当成看不见的容器。
    """
    if not location_ids:
        return {}
    location_ids = {int(x) for x in location_ids if x}
    if not location_ids:
        return {}

    existing = {
        loc.location_id: loc
        for loc in db.execute(select(Location).where(Location.location_id.in_(sorted(location_ids)[:800]))).scalars()
    }
    unknown = [
        lid
        for lid in location_ids
        if lid not in existing or existing[lid].name.startswith("Unknown")
    ]
    if not unknown:
        return {}

    added: dict[int, str] = {}

    # 第一段：普通名字（空间站、星系、星座……）
    plain = [lid for lid in unknown if lid <= INT32_MAX]
    if plain:
        resolved = resolve_names(db, client, sorted(plain))
        for location_id in plain:
            entry = resolved.get(location_id)
            name = (entry or {}).get("name") or f"Unknown #{location_id}"
            kind = KIND_BY_CATEGORY.get((entry or {}).get("category", ""), "other")
            if location_id in existing:
                existing[location_id].name = name
                if existing[location_id].kind in ("other", None):
                    existing[location_id].kind = kind
            else:
                db.add(Location(location_id=location_id, name=name, kind=kind))
            added[location_id] = name

    # 第二段：建筑（1e12+），必须带 token
    structures = [lid for lid in unknown if lid > INT32_MAX]
    if structures:
        resolved_struct = resolve_structures(db, client, structures)
        for location_id in structures:
            entry = resolved_struct.get(location_id)
            if entry:
                name = entry["name"]
                system_id = entry.get("system_id")
                if location_id in existing:
                    existing[location_id].name = name
                    existing[location_id].kind = "structure"
                    if system_id:
                        existing[location_id].system_id = int(system_id)
                else:
                    db.add(
                        Location(
                            location_id=location_id,
                            name=name,
                            kind="structure",
                            system_id=int(system_id) if system_id else None,
                        )
                    )
                added[location_id] = name
            elif location_id not in existing:
                # 查不到也别留空：标成结构占位，避免每轮重试都白打 ESI
                db.add(
                    Location(
                        location_id=location_id,
                        name=f"Structure #{location_id}",
                        kind="structure",
                    )
                )
    db.flush()
    return added