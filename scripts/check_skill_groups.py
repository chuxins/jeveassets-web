"""看技能对应的 type 在 item_types 里的元数据完整度。"""
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import CharacterSkill, ItemType

db = SessionLocal()

rows = db.execute(
    select(
        ItemType.type_id,
        ItemType.name,
        ItemType.name_zh,
        ItemType.group_id,
        ItemType.group_name,
        ItemType.group_name_zh,
    )
    .select_from(CharacterSkill)
    .join(ItemType, ItemType.type_id == CharacterSkill.skill_id, isouter=True)
    .where(CharacterSkill.skill_id.in_([3300, 3319, 3413, 3402]))
).all()

print("抽查几个技能 type：")
for tid, name, zh, gid, gname, gzh in rows:
    print(
        f"  type={tid:<6} name={str(name)[:18]:20} zh={str(zh)[:10]:12} "
        f"group_id={gid} group={str(gname)[:20]:22} group_zh={gzh!r}"
    )

total_skills = db.scalar(select(func.count()).select_from(CharacterSkill))
print(f"\nCharacterSkill 行数: {total_skills}")

matched = db.scalar(
    select(func.count())
    .select_from(CharacterSkill)
    .join(ItemType, ItemType.type_id == CharacterSkill.skill_id)
)
print(f"能 join 上 item_types 的: {matched}")

missing_gid = db.scalar(
    select(func.count(func.distinct(CharacterSkill.skill_id)))
    .select_from(CharacterSkill)
    .join(ItemType, ItemType.type_id == CharacterSkill.skill_id, isouter=True)
    .where(ItemType.group_id.is_(None))
)
print(f"缺 group_id 的 skill_id 数: {missing_gid}")

missing_zh = db.scalar(
    select(func.count(func.distinct(ItemType.group_id)))
    .select_from(CharacterSkill)
    .join(ItemType, ItemType.type_id == CharacterSkill.skill_id)
    .where(ItemType.group_name_zh.is_(None))
)
print(f"有 group_id 但缺中文组名的组数: {missing_zh}")

print("\n这些组的现状：")
groups = db.execute(
    select(ItemType.group_id, ItemType.group_name, ItemType.group_name_zh, func.count().label("n"))
    .select_from(CharacterSkill)
    .join(ItemType, ItemType.type_id == CharacterSkill.skill_id)
    .group_by(ItemType.group_id, ItemType.group_name, ItemType.group_name_zh)
    .order_by(func.count().desc())
).all()
for gid, gname, gzh, n in groups:
    print(f"  id={gid:<6} {str(gname)[:24]:26} zh={gzh!r:12} 技能 {n}")

db.close()