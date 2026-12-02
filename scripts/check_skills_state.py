"""检查技能权限与抓取状态。"""
import json

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Character, CharacterSkill, SkillQueueItem, TaskState


db = SessionLocal()
SKILL_SCOPES = {"esi-skills.read_skills.v1", "esi-skills.read_skillqueue.v1"}

for c in db.scalars(select(Character).order_by(Character.id)):
    scopes = set(json.loads(c.scopes_json or "[]"))
    has = SKILL_SCOPES & scopes
    n_skill = db.scalar(
        select(func.count()).select_from(CharacterSkill).where(CharacterSkill.character_id == c.id)
    )
    n_queue = db.scalar(
        select(func.count()).select_from(SkillQueueItem).where(SkillQueueItem.character_id == c.id)
    )
    print(f"{c.name:12} pk={c.id} invalid={c.invalid}")
    print(f"  scope {len(scopes)} 个，技能权限: {sorted(has) if has else '无'}")
    print(f"  技能 {n_skill} 项，队列 {n_queue} 条")

print("\n=== skills / skillqueue 任务状态 ===")
rows = list(
    db.scalars(
        select(TaskState).where(TaskState.task_type.in_(["skills", "skillqueue"]))
    )
)
if not rows:
    print("  （没有任务记录，说明还没跑过）")
for t in rows:
    ch = db.get(Character, t.character_id)
    print(
        f"  {ch.name if ch else t.character_id:12} {t.task_type:12} {t.status:6} "
        f"last={t.last_run} err={(t.error or '')[:60]}"
    )

db.close()