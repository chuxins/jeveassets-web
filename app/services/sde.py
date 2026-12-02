"""SDE 导入：把上游 jEveAssets 的 data/items.xml、locations.xml 灌进库。

上游 XML 由 EVE Toolkit 生成，字段见 jEveAssets 的 io/local/ItemsReader、LocationsReader。
items.xml 每行：
  <row category group id marketgroup meta name pi portion price product tech volume>
    <material id portionsize quantity/>
items.xml 的行数约 4.5 万；locations.xml 每行：
  c(星座名) ci(星座ID) r(星域名) ri(星域ID) s(空间站名) se(安全等级) si(空间站ID) sy(星系名) syi(星系ID)
"""
from __future__ import annotations

import logging
from pathlib import Path

from lxml import etree
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.db import utcnow
from app.models import ItemType, Location, Price

log = logging.getLogger(__name__)

ITEMS_FILE = "items.xml"
LOCATIONS_FILE = "locations.xml"


def _int(value: str | None, default: int = 0) -> int:
    try:
        return int(value) if value not in (None, "") else default
    except ValueError:
        return default


def _float(value: str | None, default: float = 0.0) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except ValueError:
        return default


def import_items(db: Session, sde_dir: Path, batch: int = 2000) -> int:
    path = Path(sde_dir) / ITEMS_FILE
    if not path.exists():
        raise FileNotFoundError(f"SDE items 文件不存在: {path}")

    total = 0
    rows: list[dict] = []
    context = etree.iterparse(str(path), events=("end",), tag="row")
    for _, elem in context:
        type_id = _int(elem.get("id"))
        name = elem.get("name")
        if type_id and name:
            portion = _int(elem.get("portion"), 1) or 1
            rows.append(
                {
                    "type_id": type_id,
                    "name": name,
                    "group_name": elem.get("group"),
                    "category_name": elem.get("category"),
                    "volume": _float(elem.get("volume")),
                    "packaged_volume": _float(elem.get("volume")),
                    "base_price": _float(elem.get("price")),
                    "meta_level": _int(elem.get("meta")),
                    "tech": elem.get("tech"),
                    "market_group": elem.get("marketgroup"),
                    "portion_size": portion,
                }
            )
        elem.clear()
        while elem.getprevious() is not None:
            del elem.getparent()[0]
        if len(rows) >= batch:
            _upsert_item_types(db, rows)
            total += len(rows)
            rows = []
    if rows:
        _upsert_item_types(db, rows)
        total += len(rows)
    db.commit()
    log.info("SDE: 导入 %s 个物品类型", total)
    return total


def _upsert_item_types(db: Session, rows: list[dict]) -> None:
    stmt = sqlite_insert(ItemType).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[ItemType.type_id],
        set_={
            "name": stmt.excluded.name,
            "group_name": stmt.excluded.group_name,
            "category_name": stmt.excluded.category_name,
            "volume": stmt.excluded.volume,
            "packaged_volume": stmt.excluded.packaged_volume,
            "base_price": stmt.excluded.base_price,
            "meta_level": stmt.excluded.meta_level,
            "tech": stmt.excluded.tech,
            "market_group": stmt.excluded.market_group,
            "portion_size": stmt.excluded.portion_size,
        },
    )
    db.execute(stmt)


def import_locations(db: Session, sde_dir: Path, batch: int = 4000) -> int:
    path = Path(sde_dir) / LOCATIONS_FILE
    if not path.exists():
        raise FileNotFoundError(f"SDE locations 文件不存在: {path}")

    total = 0
    rows: dict[int, dict] = {}
    for _, elem in etree.iterparse(str(path), events=("end",), tag="row"):
        station_id = _int(elem.get("si"))
        system_id = _int(elem.get("syi"))
        region_id = _int(elem.get("ri"))
        station_name = elem.get("s") or ""
        system_name = elem.get("sy") or ""
        common = {
            "system_id": system_id or None,
            "system_name": system_name or None,
            "region_id": region_id or None,
            "region_name": elem.get("r"),
            "security": _float(elem.get("se")) if elem.get("se") else None,
        }
        if station_id and station_name:
            rows[station_id] = {"location_id": station_id, "name": station_name, "kind": "station", **common}
        elif system_id:
            rows.setdefault(
                system_id,
                {"location_id": system_id, "name": system_name or str(system_id), "kind": "system", **common},
            )
        elif region_id:
            rows.setdefault(
                region_id,
                {"location_id": region_id, "name": elem.get("r") or str(region_id), "kind": "region", **common},
            )
        elem.clear()
        while elem.getprevious() is not None:
            del elem.getparent()[0]
        if len(rows) >= batch:
            _upsert_locations(db, list(rows.values()))
            total += len(rows)
            rows = {}
    if rows:
        _upsert_locations(db, list(rows.values()))
        total += len(rows)
    db.commit()
    log.info("SDE: 导入 %s 个地点", total)
    return total


def _upsert_locations(db: Session, rows: list[dict]) -> None:
    stmt = sqlite_insert(Location).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Location.location_id],
        set_={
            "name": stmt.excluded.name,
            "system_id": stmt.excluded.system_id,
            "system_name": stmt.excluded.system_name,
            "region_id": stmt.excluded.region_id,
            "region_name": stmt.excluded.region_name,
            "security": stmt.excluded.security,
            "kind": stmt.excluded.kind,
        },
    )
    db.execute(stmt)


def ensure_location(db: Session, location_id: int, name: str | None = None, kind: str = "other") -> None:
    """ESI 侧发现的新地点（结构/建筑）落库占位，后续由 /universe/names 补名。"""
    if db.get(Location, location_id):
        return
    db.add(Location(location_id=location_id, name=name or f"Unknown #{location_id}", kind=kind))
    db.flush()


def sync_prices_from_sde(db: Session) -> int:
    """P0 价格来源：用 SDE base_price 生成 global 兜底价，供估值回退链使用。"""
    db.execute(delete(Price).where(Price.source == "sde"))
    count = 0
    rows: list[dict] = []
    for type_id, price in db.execute(
        select(ItemType.type_id, ItemType.base_price).where(ItemType.base_price > 0)
    ):
        rows.append(
            {
                "type_id": type_id,
                "source": "sde",
                "location_type": "global",
                "location_id": 0,
                "mode": "sell_avg",
                "price": float(price),
                "updated_at": utcnow(),
            }
        )
        if len(rows) >= 2000:
            db.execute(sqlite_insert(Price).values(rows))
            count += len(rows)
            rows = []
    if rows:
        db.execute(sqlite_insert(Price).values(rows))
        count += len(rows)
    db.commit()
    log.info("SDE: 生成 %s 条兜底价格", count)
    return count


def item_type_count(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(ItemType)) or 0)


def location_count(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(Location)) or 0)