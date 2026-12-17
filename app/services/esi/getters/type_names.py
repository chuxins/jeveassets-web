"""物品与组的中文名：按 ESI 官方译名补齐 `ItemType.name_zh` / `group_name_zh`。

两个前提事实决定了实现方式：

1. SDE 的 `items.xml` 只给 `group="Plagioclase"` 这种**组名**，不给组 id；
   中文组名只能按 `group_id` 查 `/universe/groups/{id}/?language=zh`，
   所以 `group_id` 必须先由 type 端点回填。
2. 这两类端点都没有批量接口，只能逐个查。公共 universe 端点是只读、
   带 ETag、不计 ESI 错误配额的，所以这里用线程池并发，不走串行闸门。

647 个物品约 15 秒，之后每次只需补新出现的几十个。
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import httpx
from sqlalchemy import and_, func, or_, select, union
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Asset, Character, CharacterSkill, ItemType
from app.services.esi.base_getter import BaseGetter
from app.services.esi.client import EsiClient

log = logging.getLogger(__name__)

LANGUAGE = "zh"
WORKERS = 8
HTTP_TIMEOUT = 20.0
PERSIST_CHUNK = 500


def missing_meta_types(db: Session, limit: int = 20000) -> list[int]:
    """还要去抓的 type：被**资产或技能**引用，且中文名或 group_id 还缺。

    早期只挑 `Asset.type_id`，于是技能书这类「不进机库但要看名字和分组」的 type
    永远补不上 `group_id`——而中文组名必须按 group_id 查 ESI，
    结果技能分组全是英文（`Gunnery` / `Missiles`）。
    """
    used = union(
        select(Asset.type_id).distinct(),
        select(CharacterSkill.skill_id).distinct(),
    ).subquery()
    stmt = (
        select(ItemType.type_id)
        .where(
            # 资产/技能里用到的 + 全部技能书（技能目录要按 SDE 全量展示，
            # 590 个技能的中文组名和 group_id 都得先补齐，否则「飞船操控学」
            # 只有练过的那几十个能归到组里，剩下的全掉进 None 组）
            or_(
                ItemType.type_id.in_(select(used.c.type_id)),
                ItemType.category_name == "Skill",
            ),
            or_(
                ItemType.name_zh.is_(None),
                ItemType.group_id.is_(None),
                # 只对技能补 published：全量 3.8 万物品逐个查太慢，
                # 而技能目录要用它过滤未发布/占位条目
                and_(ItemType.category_name == "Skill", ItemType.published.is_(None)),
            ),
        )
        .order_by(ItemType.type_id)
        .limit(limit)
    )
    return [int(tid) for (tid,) in db.execute(stmt)]


def missing_zh_groups(db: Session, limit: int = 5000) -> list[int]:
    """还缺中文名的组。"""
    stmt = (
        select(ItemType.group_id)
        .where(ItemType.group_id.is_not(None), ItemType.group_name_zh.is_(None))
        .distinct()
        .limit(limit)
    )
    return [int(g) for (g,) in db.execute(stmt)]


def _get_json(client: httpx.Client, path: str, retries: int = 2) -> dict[str, Any] | None:
    url = f"{settings.esi_base_url}{path}"
    for attempt in range(retries + 1):
        try:
            resp = client.get(url, params={"language": LANGUAGE, "datasource": "tranquility"})
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code in (420, 429):
                continue
        except (httpx.HTTPError, ValueError):
            pass
        if attempt == retries:
            return None
    return None


def _fetch_type(client: httpx.Client, type_id: int) -> tuple[int, str | None, int | None, bool | None]:
    payload = _get_json(client, f"/universe/types/{type_id}/")
    if not payload:
        return type_id, None, None, None
    name = str(payload.get("name") or "").strip() or None
    try:
        group_id = int(payload["group_id"]) if payload.get("group_id") is not None else None
    except (TypeError, ValueError):
        group_id = None
    published = payload.get("published")
    if not isinstance(published, bool):
        published = None
    return type_id, name, group_id, published


def _fetch_group(client: httpx.Client, group_id: int) -> tuple[int, str | None]:
    payload = _get_json(client, f"/universe/groups/{group_id}/")
    if not payload:
        return group_id, None
    return group_id, (str(payload.get("name") or "").strip() or None)


def _run_parallel(items, worker, progress=None, label: str = ""):
    """通用并发收尾：8 线程 + 每 200 个报一次进度。"""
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
            futures = [pool.submit(worker, client, item) for item in items]
            for future in as_completed(futures):
                out.append(future.result())
                done += 1
                if progress and done % 200 == 0:
                    progress("info", f"{label}进度 {done}/{len(items)}")
    return out


def fetch_type_meta(
    type_ids: list[int], progress: Callable[[str, str], None] | None = None
) -> dict[int, tuple[str | None, int | None, bool | None]]:
    """返回 {type_id: (中文名, group_id, published)}。"""
    result = _run_parallel(type_ids, _fetch_type, progress, "物品中文名")
    return {tid: (name, gid, published) for tid, name, gid, published in result}


def fetch_group_names(
    group_ids: list[int], progress: Callable[[str, str], None] | None = None
) -> dict[int, str]:
    result = _run_parallel(group_ids, _fetch_group, progress, "组中文名")
    return {gid: name for gid, name in result if name}


def schedule_backfill(db: Session, type_ids: Any) -> bool:
    """这批 type 里还有缺中文名的，就把全局「物品中文名」任务提前到下一轮。

    没有这一步的话：技能任务 TTL 是 1 小时、中文名任务是 24 小时，新学的技能书
    要等一整天才会显示中文（`Cruise Missiles` 挂着英文名）。这里只检查**本次
    涉及到的** type，补齐之后不再反复排期。
    """
    ids = {int(t) for t in (type_ids or []) if t}
    if not ids:
        return False
    missing = db.scalar(
        select(func.count())
        .select_from(ItemType)
        .where(
            ItemType.type_id.in_(list(ids)),
            or_(
                ItemType.name_zh.is_(None),
                ItemType.group_id.is_(None),
                # 只对技能补 published：全量 3.8 万物品逐个查太慢，
                # 而技能目录要用它过滤未发布/占位条目
                and_(ItemType.category_name == "Skill", ItemType.published.is_(None)),
            ),
        )
    )
    if not missing:
        return False

    from app.db import utcnow
    from app.models import GlobalTaskState

    state = db.get(GlobalTaskState, TypeNamesGetter.task)
    if state is None:
        db.add(GlobalTaskState(task_type=TypeNamesGetter.task, next_update=utcnow(), status="idle"))
    else:
        state.next_update = utcnow()
        state.status = "idle"
    db.commit()
    return True


class TypeNamesGetter(BaseGetter):
    """全局任务：补物品中文名、group_id、组中文名。"""

    task = "type_names"
    default_ttl = 86400
    requires_character = False
    uses_esi = False  # 自己发 HTTP，不占 ESI 错误配额闸门

    def fetch(self, client: EsiClient, character: Character | None) -> Any:  # pragma: no cover
        return None

    def convert(self, payload: Any, character: Character | None) -> list[dict[str, Any]]:  # pragma: no cover
        return []

    def persist(self, db: Session, character: Character | None, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        mapping = {int(r["type_id"]): r for r in rows}
        written = 0
        ids = list(mapping)
        for start in range(0, len(ids), PERSIST_CHUNK):
            part = ids[start : start + PERSIST_CHUNK]
            for obj in db.execute(select(ItemType).where(ItemType.type_id.in_(part))).scalars():
                row = mapping.get(obj.type_id) or {}
                changed = False
                name_zh = row.get("name_zh")
                if name_zh and obj.name_zh != name_zh:
                    obj.name_zh = name_zh
                    changed = True
                group_id = row.get("group_id")
                if group_id and obj.group_id != group_id:
                    obj.group_id = int(group_id)
                    changed = True
                published = row.get("published")
                if published is not None and obj.published != published:
                    obj.published = bool(published)
                    changed = True
                group_zh = row.get("group_name_zh")
                if group_zh and obj.group_name_zh != group_zh:
                    obj.group_name_zh = group_zh
                    changed = True
                if changed:
                    written += 1
        db.flush()
        return written

    def _execute(
        self,
        db: Session,
        client: EsiClient | None,
        character: Character | None,
        progress: Callable[[str, str], None] | None,
    ) -> tuple[int, Any, str]:
        types = missing_meta_types(db)
        written = 0

        # 第一步：先把 type 的中文名和 group_id 落库。
        # 顺序很关键——组中文名要按 group_id 回填，而 group_id 此刻还只存在于内存里，
        # 先写库再查组，否则 select(group_id in ...) 一条也命中不了。
        if types:
            if progress:
                progress("info", f"需要补中文名的物品：{len(types)} 个")
            meta = fetch_type_meta(types, progress)
            rows = [
                {
                    "type_id": tid,
                    "name_zh": name_zh,
                    "group_id": group_id,
                    "published": published,
                }
                for tid, (name_zh, group_id, published) in meta.items()
            ]
            written += self.persist(db, None, rows)
            db.flush()

        # 第二步：此时 group_id 已经在库里了，再补组中文名
        groups = missing_zh_groups(db)
        if groups:
            if progress:
                progress("info", f"需要补中文名的组：{len(groups)} 个")
            names = fetch_group_names(groups, progress)
            for obj in db.execute(
                select(ItemType).where(ItemType.group_id.in_(list(names)))
            ).scalars():
                name = names.get(obj.group_id)
                if name and obj.group_name_zh != name:
                    obj.group_name_zh = name
                    written += 1
            db.flush()

        if not types and not groups:
            return 0, None, "中文名已齐"

        db.commit()
        return written, None, f"补中文名 {written} 个（组 {len(groups)} 个）"


__all__ = [
    "TypeNamesGetter",
    "missing_meta_types",
    "missing_zh_groups",
    "schedule_backfill",
    "fetch_type_meta",
    "fetch_group_names",
]
