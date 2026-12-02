"""地点中文名：星域、星系、空间站的官方译名。

和物品/组一样，ESI 没有批量接口，只能逐个查，但每个端点都支持 `?language=zh`：

    /universe/regions/{id}/?language=zh   → 绝地之域
    /universe/systems/{id}/?language=zh   → 1DH-SX
    /universe/stations/{id}/?language=zh  → ...

三者都只对**资产真正用到**的地点查，且查过就落库，之后只补新的。
建筑（structure）不走这里：`/universe/structures/{id}` 要角色在建筑里有船才行，
放在资产抓取时顺带解析更合适。
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Asset, Character, Location
from app.services.esi.base_getter import BaseGetter
from app.services.esi.client import EsiClient
from app.services.i18n import zh_station_name

log = logging.getLogger(__name__)

LANGUAGE = "zh"
WORKERS = 8
HTTP_TIMEOUT = 20.0
CHUNK = 500

# kind → ESI 路径段
ENDPOINT_BY_KIND = {
    "station": "stations",
    "system": "systems",
    "solar_system": "systems",
}


def _get_json(client: httpx.Client, path: str, retries: int = 2) -> dict[str, Any] | None:
    url = f"{settings.esi_base_url}{path}"
    for attempt in range(retries + 1):
        try:
            resp = client.get(url, params={"language": LANGUAGE, "datasource": "tranquility"})
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code in (420, 429):
                continue
            if resp.status_code in (400, 404):
                return None
        except (httpx.HTTPError, ValueError):
            pass
        if attempt == retries:
            return None
    return None


def _fetch_name(client: httpx.Client, kind: str, location_id: int) -> tuple[int, str | None]:
    segment = ENDPOINT_BY_KIND.get(kind)
    if segment is None:
        return location_id, None
    payload = _get_json(client, f"/universe/{segment}/{location_id}/")
    if not payload:
        return location_id, None
    name = str(payload.get("name") or "").strip() or None
    return location_id, name


def _fetch_by_segment(client: httpx.Client, segment: str, item_id: int) -> tuple[int, str | None]:
    payload = _get_json(client, f"/universe/{segment}/{item_id}/")
    if not payload:
        return item_id, None
    return item_id, (str(payload.get("name") or "").strip() or None)


def _fetch_station(client: httpx.Client, location_id: int) -> tuple[int, dict[str, Any] | None]:
    return location_id, _get_json(client, f"/universe/stations/{location_id}/")


def _fetch_corp(client: httpx.Client, corp_id: int) -> tuple[int, str | None]:
    # 注意：公司信息在 /corporations/{id}/，不在 /universe/ 下面
    # （/universe/corporations/{id}/ 会 404，白白多一轮重试）
    payload = _get_json(client, f"/corporations/{corp_id}/")
    if not payload:
        return corp_id, None
    return corp_id, (str(payload.get("name") or "").strip() or None)


def _parallel(items, worker, progress=None, label: str = "", step: int = 100):
    if not items:
        return []
    out = []
    done = 0
    with httpx.Client(
        timeout=HTTP_TIMEOUT,
        headers={"User-Agent": settings.esi_user_agent},
        limits=httpx.Limits(max_connections=WORKERS + 2),
    ) as client:
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            futures = [pool.submit(worker, client, *item) for item in items]
            for future in as_completed(futures):
                out.append(future.result())
                done += 1
                if progress and done % step == 0:
                    progress("info", f"{label}进度 {done}/{len(items)}")
    return out


def _used_locations():
    """资产真正引用到的地点 id 子查询：容器内的资产要看 root_location_id，
    但也有只有 location_id 的情况（比如地点本身就是容器），两个都要算。"""
    roots = select(Asset.root_location_id).where(Asset.root_location_id.is_not(None)).distinct()
    direct = select(Asset.location_id).distinct()
    return Location.location_id.in_(roots), Location.location_id.in_(direct)


def pending_locations(db: Session) -> list[tuple[str, int]]:
    """资产用到、且还没有中文名的地点（kind, location_id）。"""
    root_cond, direct_cond = _used_locations()
    stmt = (
        select(Location.kind, Location.location_id)
        .where(
            or_(root_cond, direct_cond),
            Location.name_zh.is_(None),
            Location.kind.in_(list(ENDPOINT_BY_KIND)),
        )
        .order_by(Location.location_id)
    )
    return [(str(kind), int(lid)) for kind, lid in db.execute(stmt)]


def pending_regions(db: Session) -> list[int]:
    root_cond, direct_cond = _used_locations()
    stmt = (
        select(Location.region_id)
        .where(
            or_(root_cond, direct_cond),
            Location.region_id.is_not(None),
            Location.region_name_zh.is_(None),
        )
        .distinct()
    )
    return [int(rid) for (rid,) in db.execute(stmt)]


def pending_systems(db: Session) -> list[int]:
    root_cond, direct_cond = _used_locations()
    stmt = (
        select(Location.system_id)
        .where(
            or_(root_cond, direct_cond),
            Location.system_id.is_not(None),
            Location.system_name_zh.is_(None),
        )
        .distinct()
    )
    return [int(sid) for (sid,) in db.execute(stmt)]


def _backfill_structure_regions(db: Session) -> int:
    """建筑行没有 region_id，从同星系的 system 行继承（SDE 导入的星系行是带星域的）。

    这段必须无条件跑：`pending_*` 队列空了不代表建筑就有星域了。
    """
    patched = 0
    for obj in db.execute(
        select(Location).where(
            Location.kind == "structure",
            Location.system_id.is_not(None),
            or_(Location.region_id.is_(None), Location.security.is_(None)),
        )
    ).scalars():
        sys_row = db.get(Location, obj.system_id)
        if sys_row is None:
            continue
        changed = False
        if obj.region_id is None and sys_row.region_id is not None:
            obj.region_id = sys_row.region_id
            obj.region_name = sys_row.region_name
            obj.region_name_zh = sys_row.region_name_zh
            changed = True
        # 建筑的安等就是它所在星系的安等
        if obj.security is None and sys_row.security is not None:
            obj.security = sys_row.security
            changed = True
        if changed:
            patched += 1
    if patched:
        db.flush()
    return patched


class LocationNamesGetter(BaseGetter):
    """全局任务：补星域 / 星系 / 空间站的中文名。"""

    task = "location_names"
    default_ttl = 86400
    requires_character = False
    uses_esi = False

    def fetch(self, client: EsiClient, character: Character | None) -> Any:  # pragma: no cover
        return None

    def convert(self, payload: Any, character: Character | None) -> list[dict[str, Any]]:  # pragma: no cover
        return []

    def persist(self, db: Session, character: Character | None, rows: list[dict[str, Any]]) -> int:
        return 0  # 本任务自己写库，见 _execute

    def _execute(
        self,
        db: Session,
        client: EsiClient | None,
        character: Character | None,
        progress: Callable[[str, str], None] | None,
    ) -> tuple[int, Any, str]:
        places = pending_locations(db)
        regions = pending_regions(db)
        systems = pending_systems(db)

        written = 0
        # 建筑补星域不依赖 pending 队列，先无条件跑一遍
        patched = _backfill_structure_regions(db)
        if patched:
            written += patched
            if progress:
                progress("info", f"建筑补上星域：{patched} 处")

        if not (places or regions or systems):
            if written:
                db.commit()
                return written, None, f"补地点中文名 {written} 行"
            return 0, None, "地点中文名已齐"

        # 顺序：先星系/星域（站名拼装要用星系中文），最后才处理站点
        if systems:
            if progress:
                progress("info", f"需要补中文名的星系：{len(systems)} 个")
            names = dict(
                _parallel([("systems", s) for s in systems], _fetch_by_segment, progress, "星系", 50)
            )
            for obj in db.execute(select(Location).where(Location.system_id.in_(systems))).scalars():
                name = names.get(obj.system_id)
                stored = name if name and name != obj.system_name else ""
                if obj.system_name_zh != stored:
                    obj.system_name_zh = stored
                    written += 1
            db.flush()

        if regions:
            if progress:
                progress("info", f"需要补中文名的星域：{len(regions)} 个")
            names = dict(
                _parallel([("regions", r) for r in regions], _fetch_by_segment, progress, "星域", 50)
            )
            for obj in db.execute(select(Location).where(Location.region_id.in_(regions))).scalars():
                name = names.get(obj.region_id)
                stored = name if name and name != obj.region_name else ""
                if obj.region_name_zh != stored:
                    obj.region_name_zh = stored
                    written += 1
            db.flush()

        if places:
            if progress:
                progress("info", f"需要补中文名的地点：{len(places)} 个")
            stations = [(k, lid) for k, lid in places if k == "station"]
            others = [(k, lid) for k, lid in places if k != "station"]

            # 非空间站（星系等）：端点直接给名字
            if others:
                names = dict(_parallel(others, _fetch_name, progress, "地点", 50))
                for _kind, lid in others:
                    name = names.get(lid)
                    obj = db.get(Location, lid)
                    if obj is None:
                        continue
                    stored = name if name and name != obj.name else ""
                    if obj.name_zh != stored:
                        obj.name_zh = stored
                        written += 1
                db.flush()

            # 空间站：站名是拼的，中文也得自己拼
            if stations:
                payloads = dict(
                    _parallel([(lid,) for _k, lid in stations], _fetch_station, progress, "空间站", 20)
                )
                owners = {
                    int(p["owner"])
                    for p in payloads.values()
                    if p and p.get("owner") is not None
                }
                corp_names = dict(
                    _parallel([(o,) for o in owners], _fetch_corp, progress, "所属公司", 20)
                ) if owners else {}

                for _kind, lid in stations:
                    obj = db.get(Location, lid)
                    payload = payloads.get(lid)
                    if obj is None or not payload:
                        continue
                    corp_en = corp_names.get(payload.get("owner"))
                    zh = zh_station_name(
                        station_name=obj.name,
                        system_en=obj.system_name,
                        system_zh=obj.system_name_zh,
                        corp_en=corp_en,
                    )
                    # 拼出来和英文一模一样（星系是代号、公司类型都无译名）就别存
                    stored = zh if zh and zh != obj.name else ""
                    if obj.name_zh != stored:
                        obj.name_zh = stored
                        written += 1
                db.flush()

        db.commit()
        return written, None, f"补地点中文名 {written} 行"


__all__ = ["LocationNamesGetter", "pending_locations", "pending_regions", "pending_systems"]
