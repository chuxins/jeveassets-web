"""技能相关的查询服务：未吸收的技能书、按组展开的完整目录。

这两个函数原来写在 `api/routes/skills.py` 里，路由层塞业务 SQL 不好复用也不好测，
搬到这里；路由只负责鉴权、分页和拼装响应。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.models import Asset, CharacterSkill, ItemType


def unabsorbed_skill_books(db: Session, character_ids: list[int]) -> list[dict[str, Any]]:
    """背包里还没「吸收」的技能书。

    和「已吸收但没训练」是两回事：
    - 已吸收未训练：`character_skills` 里有这条记录，只是 trained/active 都是 0；
    - 未吸收：技能书还躺在资产里（ESI 的 /skills/ 根本不会返回它），
      角色技能列表里查不到。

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


def group_catalog(db: Session, character_ids: list[int], group: str) -> list[dict[str, Any]]:
    """某一技能组的**完整目录**（SDE 里该组已发布的全部技能），叠加角色训练状态。

    为什么不能只查 character_skills：那里只有「练过的」技能，而游戏内技能目录
    是按 SDE 全量列的（例如「飞船操控学」客户端 91 个技能，角色可能只练了 38 个）。
    未发布 / 占位条目（published=False）要过滤掉，否则数量会比客户端多。
    """
    if not character_ids:
        return []

    # 先把这个中文组名映射到 group_id：SDE 里同一个组的中文名/英文名可能并存，
    # 只按名字过滤会漏掉没补中文名的那一半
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
    for cs in db.scalars(select(CharacterSkill).where(CharacterSkill.character_id.in_(character_ids))):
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


__all__ = ["unabsorbed_skill_books", "group_catalog"]
