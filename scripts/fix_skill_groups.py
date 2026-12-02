"""补技能组的元数据：group_id + 中文组名。

`type_names` 任务本身会用 union(资产, 技能) 找缺元数据的 type，
这里只是方便在服务器上单独触发一次。
"""
import time

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Character, ItemType
from app.services.jobs import GETTERS

db = SessionLocal()
try:
    c = db.scalar(select(Character).where(Character.name == "chuxins1"))
    if c is None:
        c = db.scalar(select(Character))
    print(f"用角色 {c.name} 触发 type_names ...")
    t0 = time.time()
    r = GETTERS["type_names"].run(db, c, force=True)
    print(f"  {r.status} | {r.rows} 行 | {r.message[:90]} | {time.time()-t0:.0f}s")

    # 技能组的补全情况
    from sqlalchemy import func

    from app.models import CharacterSkill

    total = db.scalar(select(func.count(func.distinct(CharacterSkill.skill_id))))
    no_gid = db.scalar(
        select(func.count(func.distinct(CharacterSkill.skill_id)))
        .select_from(CharacterSkill)
        .join(ItemType, ItemType.type_id == CharacterSkill.skill_id, isouter=True)
        .where(ItemType.group_id.is_(None))
    )
    print(f"\n技能 type {total} 个，仍缺 group_id 的 {no_gid} 个")

    rows = db.execute(
        select(ItemType.group_id, ItemType.group_name, ItemType.group_name_zh, func.count())
        .select_from(CharacterSkill)
        .join(ItemType, ItemType.type_id == CharacterSkill.skill_id)
        .group_by(ItemType.group_id, ItemType.group_name, ItemType.group_name_zh)
        .order_by(func.count().desc())
        .limit(12)
    ).all()
    print("技能组现状：")
    for gid, gname, gzh, n in rows:
        print(f"  {str(gname)[:26]:28} zh={str(gzh)[:16]:18} 技能 {n}")
finally:
    db.close()