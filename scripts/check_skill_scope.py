"""验证技能按角色过滤：全部 / 单角色分别返回什么。"""
import sys

import httpx
from sqlalchemy import select, text

from app.db import SessionLocal
from app.models import Character, User, UserSession
from app.security import new_session_id

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost"

db = SessionLocal()
user = db.scalar(select(User).order_by(User.id))
chars = list(db.scalars(select(Character).where(Character.user_id == user.id)))
device = next((c.device_id for c in chars if c.device_id), None)
sid = new_session_id()
db.add(UserSession(id=sid, user_id=user.id, device_id=device, device_label="verify"))
db.commit()
db.close()

c = httpx.Client(base_url=BASE, timeout=60, cookies={"jeve_session": sid, "jeve_device": "x"})

with_skills = [x for x in chars if x.name in ("chuxins1", "chuxins2")]
cases = [("全部", {})]
for ch in with_skills:
    cases.append((ch.name, {"character_id": str(ch.id)}))

print(f"{'范围':<12}{'技能数':>8}{'总技能点':>16}{'首组':>14}")
for label, params in cases:
    r = c.get("/api/skills", params={**params, "page_size": 5})
    b = r.json()
    s = b["summary"]
    top = s["by_group"][0]["group"] if s["by_group"] else "—"
    print(f"{label:<12}{b['meta']['total']:>8}{s['total_sp']:>16,}{top:>14}")

print()
print("单角色明细（前 3 项）：")
for ch in with_skills:
    r = c.get("/api/skills", params={"character_id": str(ch.id), "page_size": 3}).json()
    names = [f"{x['name']}({x['active_level']})" for x in r["data"]]
    print(f"  {ch.name}: {', '.join(names)}")

db = SessionLocal()
db.execute(text("delete from user_sessions where id=:i"), {"i": sid})
db.commit()
db.close()