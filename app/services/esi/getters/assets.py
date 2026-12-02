"""资产抓取：对应上游 io/esi/EsiAssetsGetter（含公司资产）。

关键点：
1. ESI 资产是**嵌套结构**（容器内 items），必须扁平化并保留 parent_id/root_id/depth；
2. 分页用 X-Pages；
3. ESI 已删除的资产要从库里清掉（上游用「全部替换」语义，这里用 delete_missing）。
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Asset, Character
from app.services.esi.base_getter import BaseGetter
from app.services.esi.client import EsiClient
from app.services.esi.getters.common import ensure_item_types, ensure_locations
from app.services.upsert import delete_missing, upsert

log = logging.getLogger(__name__)

ASSET_FIELDS = (
    "item_id",
    "type_id",
    "location_id",
    "root_location_id",
    "location_flag",
    "location_type",
    "quantity",
    "is_singleton",
    "blueprint_copy",
    "parent_id",
    "root_id",
    "depth",
)


def _collect(payload: list[Any]) -> tuple[dict[int, dict[str, Any]], dict[int, int]]:
    """展开所有资产节点，返回 (item_id → 节点, item_id → 由嵌套关系推出的父 id)。"""
    nodes: dict[int, dict[str, Any]] = {}
    implied: dict[int, int] = {}

    def walk(node: Any, parent: int | None) -> None:
        if not isinstance(node, dict) or "item_id" not in node:
            return
        try:
            item_id = int(node["item_id"])
        except (TypeError, ValueError):
            return
        nodes[item_id] = node
        if parent is not None:
            implied[item_id] = parent
        for child in node.get("items") or []:
            walk(child, item_id)

    for entry in payload or []:
        walk(entry, None)
    return nodes, implied


def flatten_assets(payload: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 ESI 资产压平成行，同时算出 parent_id / root_id / depth。

    关键：现行 ESI **不返回 `parent_id`**。容器层级靠 `location_type == "item"` 表达——
    这时 `location_id` 就是父容器的 item_id。把这一点漏了，所有资产都会变成
    「全在 depth 0、彼此平级」，货柜里的东西就再也展不开了。
    """
    nodes, implied = _collect(payload)

    def parent_of(item_id: int) -> int | None:
        node = nodes[item_id]
        raw = node.get("parent_id")
        if raw is not None:
            try:
                return int(raw)
            except (TypeError, ValueError):
                pass
        # ESI 现行：在容器里 → location_id 即父容器的 item_id（必须也在本批数据里才算）
        if str(node.get("location_type") or "").lower() == "item":
            try:
                container = int(node.get("location_id") or 0)
            except (TypeError, ValueError):
                container = 0
            if container in nodes:
                return container
        return implied.get(item_id)

    rows: list[dict[str, Any]] = []
    for item_id, node in nodes.items():
        depth = 0
        root_id = item_id
        seen = {item_id}
        cursor = parent_of(item_id)
        while cursor is not None and cursor in nodes and cursor not in seen:
            seen.add(cursor)
            root_id = cursor
            depth += 1
            cursor = parent_of(cursor)
        rows.append(
            {
                "item_id": item_id,
                "type_id": int(node.get("type_id") or 0),
                "location_id": int(node.get("location_id") or 0),
                # 顶层容器的 location_id 才是真实地点；东西在货柜里时 location_id 是货柜的 item_id
                "root_location_id": int(nodes[root_id].get("location_id") or 0),
                "location_flag": node.get("location_flag"),
                "location_type": node.get("location_type"),
                "quantity": int(node.get("quantity") or 1),
                "is_singleton": bool(node.get("is_singleton", False)),
                "blueprint_copy": bool(node.get("is_blueprint_copy", False)),
                "parent_id": parent_of(item_id),
                "root_id": root_id,
                "depth": depth,
            }
        )
    return rows


class AssetsGetter(BaseGetter):
    task = "assets"
    default_ttl = 300

    def fetch(self, client: EsiClient, character: Character) -> Any:
        if character.is_corp:
            path = f"/corporations/{character.character_id}/assets/"
        else:
            path = f"/characters/{character.character_id}/assets/"
        return client.get_pages(path)

    def convert(self, payload: Any, character: Character) -> list[dict[str, Any]]:
        rows = flatten_assets(payload)
        for row in rows:
            row["character_id"] = character.id
        return rows

    def persist(self, db: Session, character: Character, rows: list[dict[str, Any]]) -> int:
        written = upsert(db, Asset, rows, index_elements=["character_id", "item_id"], update_fields=ASSET_FIELDS)
        keep = [row["item_id"] for row in rows]
        delete_missing(db, Asset, Asset.character_id == character.id, Asset.item_id, keep)
        # 资产先落地：后面补名字要打 ESI，失败了也绝不能把已经抓到的资产一起回滚
        db.commit()

        type_ids = {row["type_id"] for row in rows if row["type_id"]}
        # 只要不是「太空里的物品」（location_type=item 且 id 是容器），都交给地点解析。
        # 建筑也可能被 ESI 标成 item，所以用 id 范围兜底判断，别信 location_type。
        location_ids = {
            row["location_id"]
            for row in rows
            if row["location_id"]
            and (row.get("location_type") != "item" or row["location_id"] > 1_000_000_000_000)
        }

        if type_ids or location_ids:
            try:
                with EsiClient(db, character) as client:
                    ensure_item_types(db, client, type_ids)
                    ensure_locations(db, client, location_ids)
                db.commit()
            except Exception as exc:  # noqa: BLE001  补名字是锦上添花，失败不能连累资产
                db.rollback()
                log.warning("资产已入库 %s 行，但补名称失败：%s", written, exc)
        return written


def character_asset_counts(db: Session, character_ids: list[int]) -> dict[int, int]:
    from sqlalchemy import func

    if not character_ids:
        return {}
    rows = db.execute(
        select(Asset.character_id, func.count()).where(Asset.character_id.in_(character_ids)).group_by(Asset.character_id)
    )
    return {cid: int(count) for cid, count in rows}