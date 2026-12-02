"""强制重抓所有有技能权限的角色。"""
import json

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Character
from app.services.jobs import GETTERS

db = SessionLocal()
try:
    for c in db.scalars(select(Character)):
        if not c.access_token:
            continue
        scopes = set(json.loads(c.scopes_json or "[]"))
        if "esi-skills.read_skills.v1" not in scopes:
            continue
        for task in ("skills", "skillqueue"):
            r = GETTERS[task].run(db, c, force=True)
            print(f"{c.name:10} {task:11} {r.status}: {r.rows} 行 | {r.message[:60]}")
finally:
    db.close()