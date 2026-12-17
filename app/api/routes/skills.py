"""技能：已训练技能列表、按组统计、训练队列。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import current_user, resolve_character_scope
from app.db import get_db
from app.models import Asset, CharacterSkill, ItemType, SkillQueueItem, User
from app.services.esi.getters.skills import skills_summary

router = APIRouter(prefix="/api", tags=["skills"])


def unabsorbed_skill_books(db: Session, character_ids: list[int]) -> list[dict[str, Any]]:
    """背包里还没「吸收」的技能书。

    和「已吸收但没训练」是两回事：
    - 已吸收未训练：`character_skills` 里有这条记录，只是 trained/active 都是 0；
    - 未吸收：技能书还躺在资产里（ESI 的 /skills/ 根本不会返回它），
      角色技能列表里查不到。以前这两类混在一个「未学习」里，分不清。

    技能书的 type_id 与技能本身相同（category=Skill），所以直接拿资产里的
    type_id 去减角色已吸收的 skill_id 就够了。
    """
    if not character_ids:
        return []

    absorbed = {
        int(sid)
        for (sid,) in db.execute(
            select(CharacterSkill.skill_id).where(CharacterSkill.character_id.in_(character_ids))
        )
    }
    rows = db.execute(
        select(
            Asset.character_id,
            Asset.type_id,
            func.sum(Asset.quantity).label("quantity"),
            ItemType.name,
            ItemType.name_zh,
            func.coalesce(ItemType.group_name_zh, ItemType.group_name).label("group_name"),
        )
        .select_from(Asset)
        .join(ItemType, ItemType.type_id == Asset.type_id)
        .where(
            Asset.character_id.in_(character_ids),
            ItemType.category_name == "Skill",
        )
        .group_by(
            Asset.character_id,
            Asset.type_id,
            ItemType.name,
            ItemType.name_zh,
            ItemType.group_name_zh,
            ItemType.group_name,
        )
    ).all()

    out: list[dict[str, Any]] = []
    for character_pk, type_id, quantity, name, name_zh, group_name in rows:
        if int(type_id) in absorbed:
            continue
        out.append(
            {
                "character_id": character_pk,
                "type_id": int(type_id),
                "name": name_zh or name or f"技能 #{type_id}",
                "group": group_name or "未分组",
                "quantity": int(quantity or 0),
            }
        )
    out.sort(key=lambda r: (r["group"], r["name"]))
    return out


def group_catalog(db: Session, ids: list[int], group: str) -> list[dict[str, Any]]:
    """某一技能组的**完整目录**（SDE 里该组的全部技能），叠加角色训练状态。

    为什么不能只查 character_skills：那里只有「练过的」技能，而游戏内技能目录
    是按 SDE 全量列的（例如「飞船操控学」一共 91 个技能，角色可能只练了 38 个）。
    组卡片和组详情都要按全量显示，否则用户会觉得列表缺了一大半。
    """
    # 先把这个中文组名映射到 group_id：SDE 里同一个组的中文名/英文名可能并存，
    # 只按名字过滤会漏掉没补中文名的那一半（飞船操控学 SDE 104 个，名字过滤只命中 38 个）
    gids = {
        int(gid)
        for (gid,) in db.execute(
            select(ItemType.group_id).where(
                ItemType.category_name == "Skill",
                or_(
                    ItemType.group_name_zh == group,
                    ItemType.group_name == group,
                ),
            )
        )
        if gid is not None
    }
    if not gids:
        return []

    sde_rows = db.execute(
        select(
            ItemType.type_id,
            ItemType.name,
            ItemType.name_zh,
            ItemType.group_id,
            ItemType.group_name,
            ItemType.group_name_zh,
        ).where(
            ItemType.category_name == "Skill",
            ItemType.group_id.in_(gids),
            ItemType.published.is_not(False),  # 和客户端一致：不列未发布/占位技能
        )
    ).all()

    # 多角色时同一技能可能被多个号练过：只保留等级最高的那条用于展示
    trained: dict[int, CharacterSkill] = {}
    for cs in db.scalars(select(CharacterSkill).where(CharacterSkill.character_id.in_(ids))):
        prev = trained.get(cs.skill_id)
        if prev is None or cs.trained_level > prev.trained_level:
            trained[cs.skill_id] = cs

    out: list[dict[str, Any]] = []
    for type_id, name, name_zh, group_id, group_name, group_name_zh in sde_rows:
        zh_group = group_name_zh or group_name or "未知分组"
        cs = trained.get(int(type_id))
        out.append(
            {
                "character_id": cs.character_id if cs else 0,
                "character": "",
                "skill_id": int(type_id),
                "name": name_zh or name or f"技能 #{type_id}",
                "group": zh_group,
                "group_id": group_id,
                "active_level": cs.active_level if cs else 0,
                "trained_level": cs.trained_level if cs else 0,
                "skillpoints": cs.skillpoints if cs else 0,
                "in_catalog": True,
            }
        )
    # 练过的排前面：先按等级、再按技能点、最后按名字
    out.sort(key=lambda r: (-r["trained_level"], -r["skillpoints"], r["name"]))
    return out


@router.get("/skills")
def list_skills(
    character_id: int | None = None,
    group: str | None = Query(default=None, description="按技能组过滤（中文组名）"),
    only_trained: bool = Query(default=True, description="只看已训练到 1 级以上的"),
    page: int = 1,
    page_size: int = 100,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """技能列表 + 概况。

    技能名和分组来自 `item_types`——`skill_id` 就是技能书的 type_id，
    所以不用维护单独的技能字典表。
    """
    characters = resolve_character_scope(db, user, character_id)
    ids = [c.id for c in characters]
    page = max(1, int(page or 1))
    page_size = min(500, max(1, int(page_size or 100)))

    if not ids:
        return {
            "data": [],
            "meta": {"total": 0, "page": page, "page_size": page_size},
            "summary": skills_summary(db, []),
        }

    char_map = {c.id: c.name for c in characters}
    if group and not only_trained:
        # 组内完整目录（含从来没练过的），供点开卡片时展示
        data = group_catalog(db, ids, group)
    else:
        stmt = (
            select(
                CharacterSkill,
                ItemType.type_id,
                ItemType.name,
                ItemType.name_zh,
                ItemType.group_id,
                ItemType.group_name,
                ItemType.group_name_zh,
            )
            .select_from(CharacterSkill)
            .join(ItemType, ItemType.type_id == CharacterSkill.skill_id, isouter=True)
            .where(CharacterSkill.character_id.in_(ids))
        )
        rows = list(db.execute(stmt))

        data = []
        for (
            skill,
            _type_id,
            name,
            name_zh,
            group_id,
            group_name,
            group_name_zh,
        ) in rows:
            zh_group = group_name_zh or group_name or "未知分组"
            if group and zh_group != group:
                continue
            if only_trained and skill.trained_level <= 0:
                continue
            data.append(
                {
                    "character_id": skill.character_id,
                    "character": char_map.get(skill.character_id, ""),
                    "skill_id": skill.skill_id,
                    "name": name_zh or name or f"技能 #{skill.skill_id}",
                    "group": zh_group,
                    "group_id": group_id,
                    "active_level": skill.active_level,
                    "trained_level": skill.trained_level,
                    "skillpoints": skill.skillpoints,
                }
            )
        data.sort(key=lambda x: (-x["skillpoints"], x["name"]))
    total = len(data)
    page_rows = data[(page - 1) * page_size : page * page_size]

    # 队列也带上技能名，前端不用再查一遍
    queue = skills_summary(db, ids)["queue"]
    if queue:
        q_types = {q["skill_id"] for q in queue}
        names = {
            t.type_id: (t.name_zh or t.name)
            for t in db.scalars(select(ItemType).where(ItemType.type_id.in_(list(q_types))))
        }
        queue = [
            {**q, "name": names.get(q["skill_id"], f"技能 #{q['skill_id']}")} for q in queue
        ]

    summary = skills_summary(db, ids)
    summary["queue"] = queue
    # 背包里还没吸收的技能书（和「已吸收未训练」是两类，前端分别标记）
    summary["unabsorbed"] = unabsorbed_skill_books(db, ids)
    return {
        "data": page_rows,
        "meta": {"total": total, "page": page, "page_size": page_size},
        "summary": summary,
    }


@router.get("/skills/queue")
def skill_queue(
    character_id: int | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """训练队列（单角色时就是「我正在练什么」）。"""
    characters = resolve_character_scope(db, user, character_id)
    ids = [c.id for c in characters]
    if not ids:
        return {"data": [], "meta": {"count": 0, "seconds": 0, "finish": None}}

    items = list(
        db.scalars(
            select(SkillQueueItem)
            .where(SkillQueueItem.character_id.in_(ids))
            .order_by(SkillQueueItem.character_id, SkillQueueItem.queue_position)
        )
    )
    names = {
        t.type_id: (t.name_zh or t.name)
        for t in db.scalars(
            select(ItemType).where(
                ItemType.type_id.in_([i.skill_id for i in items] or [0])
            )
        )
    }
    char_map = {c.id: c.name for c in characters}

    data = [
        {
            "character_id": i.character_id,
            "character": char_map.get(i.character_id, ""),
            "position": i.queue_position,
            "skill_id": i.skill_id,
            "name": names.get(i.skill_id, f"技能 #{i.skill_id}"),
            "finished_level": i.finished_level,
            "start_date": i.start_date,
            "finish_date": i.finish_date,
            "level_end_sp": i.level_end_sp,
            "training_start_sp": i.training_start_sp,
        }
        for i in items
    ]

    summary = skills_summary(db, ids)
    return {
        "data": data,
        "meta": {
            "count": len(data),
            "seconds": summary["queue_seconds"],
            "finish": summary["queue_finish"],
        },
    }
