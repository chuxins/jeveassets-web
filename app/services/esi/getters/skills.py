"""技能：已训练技能 + 训练队列。

ESI 的两个端点：
    GET /characters/{id}/skills/        → 每项技能的等级和技能点
    GET /characters/{id}/skillqueue/    → 训练队列

技能名的来源：`skill_id` 就是技能书的 `type_id`，直接 join `item_types` 拿中英文名，
不单独维护技能表。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.db import utcnow
from app.models import Character, CharacterSkill, ItemType, SkillQueueItem
from app.services.esi.base_getter import BaseGetter
from app.services.esi.client import EsiClient
from app.services.upsert import upsert

SKILL_FIELDS = ("active_level", "trained_level", "skillpoints", "updated_at")

log = logging.getLogger(__name__)


def _parse_time(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


class SkillsGetter(BaseGetter):
    task = "skills"
    # 技能点在训练中持续增长，1 小时刷新一次；ESI 有 expires 头时以头为准
    default_ttl = 3600

    def fetch(self, client: EsiClient, character: Character) -> Any:
        # `client.get()` 返回 `(json, headers)` 元组——直接 return 会让 convert 收到
        # 元组，`isinstance(payload, dict)` 判否，静默变成空列表：
        # 任务显示 ok，但一条数据都没写。这个坑踩过一次。
        payload, _headers = client.get(f"/characters/{character.character_id}/skills/")
        return payload

    def convert(self, payload: Any, character: Character) -> list[dict[str, Any]]:
        if not isinstance(payload, dict):
            return []
        # 顶层 total_sp 能从每项求和算出来，但 unallocated_sp（技能提取器提取后
        # 还没分配的点）不在 skills 数组里。游戏内「总技能点」= 两者相加，
        # 少算这一块就会比游戏内永远低一截（chuxins1 差 331 万）。
        try:
            character.unallocated_sp = int(payload.get("unallocated_sp") or 0)
        except (TypeError, ValueError):
            character.unallocated_sp = 0

        rows: list[dict[str, Any]] = []
        for item in payload.get("skills") or []:
            if not isinstance(item, dict) or "skill_id" not in item:
                continue
            rows.append(
                {
                    "character_id": character.id,
                    "skill_id": int(item["skill_id"]),
                    "active_level": int(item.get("active_skill_level") or 0),
                    "trained_level": int(item.get("trained_skill_level") or 0),
                    "skillpoints": int(item.get("skillpoints_in_skill") or 0),
                    "updated_at": utcnow(),
                }
            )
        return rows

    def persist(self, db: Session, character: Character, rows: list[dict[str, Any]]) -> int:
        if not rows:
            # 已训练技能不可能为 0——空列表只可能是权限不够或解析失败。
            # 以前这里静默清空，任务状态还是 ok，排查了很久才发现。
            existing = db.scalar(
                select(func.count()).select_from(CharacterSkill).where(
                    CharacterSkill.character_id == character.id
                )
            )
            if existing:
                log.warning(
                    "角色 %s 的技能返回空，保留库里已有的 %s 条（可能是 scope 或解析问题）",
                    character.name,
                    existing,
                )
                return 0
            log.warning("角色 %s 的技能返回空，且库里也没有", character.name)
            return 0
        written = upsert(
            db,
            CharacterSkill,
            rows,
            index_elements=["character_id", "skill_id"],
            update_fields=list(SKILL_FIELDS),
        )
        # 技能不会凭空消失，但重制/退款可能有；按本次结果对齐
        keep = {row["skill_id"] for row in rows}
        existing = {
            sid
            for (sid,) in db.execute(
                select(CharacterSkill.skill_id).where(CharacterSkill.character_id == character.id)
            )
        }
        stale = existing - keep
        if stale:
            db.execute(
                delete(CharacterSkill).where(
                    CharacterSkill.character_id == character.id,
                    CharacterSkill.skill_id.in_(list(stale)),
                )
            )
        db.commit()
        # 新学的技能书通常还没有中文名。中文名任务是 24 小时 TTL，不在这里
        # 提前排期的话，技能面板会挂着英文名等一整天。
        try:
            from app.services.esi.getters.type_names import schedule_backfill

            if schedule_backfill(db, keep):
                log.info("角色 %s 有技能缺中文名，已把 type_names 排到下一轮", character.name)
        except Exception:  # noqa: BLE001  补名失败不该影响技能入库
            log.debug("排期中文名补抓失败", exc_info=True)
        return written


class SkillQueueGetter(BaseGetter):
    task = "skillqueue"
    # 队列会随时改（插队、清空），比技能本身更频繁
    default_ttl = 1800

    def fetch(self, client: EsiClient, character: Character) -> Any:
        payload, _headers = client.get(f"/characters/{character.character_id}/skillqueue/")
        return payload

    def convert(self, payload: Any, character: Character) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for idx, item in enumerate(payload or []):
            if not isinstance(item, dict) or "skill_id" not in item:
                continue
            rows.append(
                {
                    "character_id": character.id,
                    "queue_position": int(item.get("queue_position", idx)),
                    "skill_id": int(item["skill_id"]),
                    "finished_level": int(item.get("finished_level") or 0),
                    "start_date": _parse_time(item.get("start_date")),
                    "finish_date": _parse_time(item.get("finish_date")),
                    "level_start_sp": int(item.get("level_start_sp") or 0),
                    "level_end_sp": int(item.get("level_end_sp") or 0),
                    "training_start_sp": int(item.get("training_start_sp") or 0),
                }
            )
        return rows

    def persist(self, db: Session, character: Character, rows: list[dict[str, Any]]) -> int:
        # 队列是整体替换的：改顺序、插队、清空都很常见，增量合并会留垃圾
        db.execute(delete(SkillQueueItem).where(SkillQueueItem.character_id == character.id))
        for row in rows:
            db.add(SkillQueueItem(**row))
        db.commit()
        # 队列里可能有还没学过的技能书，同样需要中文名
        try:
            from app.services.esi.getters.type_names import schedule_backfill

            if schedule_backfill(db, {row["skill_id"] for row in rows}):
                log.info("角色 %s 的技能队列有缺中文名的技能，已排期补抓", character.name)
        except Exception:  # noqa: BLE001
            log.debug("排期中文名补抓失败", exc_info=True)
        return len(rows)


def skills_summary(db: Session, character_ids: list[int]) -> dict[str, Any]:
    """技能概况：总技能点、技能数、分组分布、队列剩余时间。"""
    if not character_ids:
        return {
            "total_sp": 0,
            "updated_at": None,
            "skill_count": 0,
            "by_group": [],
            "queue": [],
            "queue_seconds": 0,
            "queue_finish": None,
            "unallocated_sp": 0,
        }

    total_sp = int(
        db.scalar(
            select(func.coalesce(func.sum(CharacterSkill.skillpoints), 0)).where(
                CharacterSkill.character_id.in_(character_ids)
            )
        )
        or 0
    )
    skill_count = int(
        db.scalar(
            select(func.count()).select_from(CharacterSkill).where(
                CharacterSkill.character_id.in_(character_ids)
            )
        )
        or 0
    )

    # 按技能组聚合（技能组来自 item_types.group_name_zh）
    group_rows = db.execute(
        select(
            ItemType.group_id,
            func.coalesce(ItemType.group_name_zh, ItemType.group_name).label("group_name"),
            func.count().label("skills"),
            func.coalesce(func.sum(CharacterSkill.skillpoints), 0).label("sp"),
        )
        .select_from(CharacterSkill)
        .join(ItemType, ItemType.type_id == CharacterSkill.skill_id, isouter=True)
        .where(CharacterSkill.character_id.in_(character_ids))
        .group_by(ItemType.group_id, ItemType.group_name_zh, ItemType.group_name)
        .order_by(func.coalesce(func.sum(CharacterSkill.skillpoints), 0).desc())
    ).all()
    # SDE 里每个组一共有多少技能：游戏内技能目录的「91」就是这个数，
    # `skills` 只是角色练过的数量，两个一起给前端（卡片显示 38 / 91）
    sde_totals = {
        int(gid): int(total)
        for gid, total in db.execute(
            select(ItemType.group_id, func.count())
            .where(
                ItemType.category_name == "Skill",
                ItemType.group_id.is_not(None),
                ItemType.published.is_not(False),   # 未发布/占位条目客户端不显示
            )
            .group_by(ItemType.group_id)
        )
    }
    by_group = [
        {
            "group_id": gid,
            "group": gname or "未知分组",
            "skills": int(skills),
            "total": sde_totals.get(int(gid) if gid is not None else -1, int(skills)),
            "sp": int(sp),
        }
        for gid, gname, skills, sp in group_rows
    ]

    # 队列：按位置排，算总时长
    queue_rows = db.execute(
        select(SkillQueueItem)
        .where(SkillQueueItem.character_id.in_(character_ids))
        .order_by(SkillQueueItem.character_id, SkillQueueItem.queue_position)
    ).scalars()
    queue = []
    finish: datetime | None = None
    now = utcnow()
    for item in queue_rows:
        if item.finish_date and (finish is None or item.finish_date > finish):
            finish = item.finish_date
        queue.append(
            {
                "character_id": item.character_id,
                "position": item.queue_position,
                "skill_id": item.skill_id,
                "finished_level": item.finished_level,
                "start_date": item.start_date,
                "finish_date": item.finish_date,
            }
        )

    queue_seconds = int((finish - now).total_seconds()) if finish else 0
    # 数据新鲜度：技能点在训练中每小时都会变，页面要能看出这份数据是多久前抓的
    newest = db.scalar(
        select(func.max(CharacterSkill.updated_at)).where(
            CharacterSkill.character_id.in_(character_ids)
        )
    )
    # 未分配技能点：游戏内「总技能点」把这块也算进去
    unallocated = int(
        db.scalar(
            select(func.coalesce(func.sum(Character.unallocated_sp), 0)).where(
                Character.id.in_(character_ids)
            )
        )
        or 0
    )
    return {
        "total_sp": total_sp,
        "unallocated_sp": unallocated,
        "updated_at": newest.isoformat(timespec="seconds") if newest else None,
        "skill_count": skill_count,
        "by_group": by_group,
        "queue": queue,
        "queue_seconds": max(0, queue_seconds),
        "queue_finish": finish,
    }


__all__ = ["SkillQueueGetter", "SkillsGetter", "skills_summary"]
