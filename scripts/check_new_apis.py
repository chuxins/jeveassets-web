"""检查 /api/comparison 和 /api/skills 的返回。

用法：python scripts/check_new_apis.py [base_url]
本地默认 http://localhost；服务器上要打 http://127.0.0.1:5098
（80 端口是 nginx，server_name 不匹配 localhost 会走到别的站点）。
"""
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

c = httpx.Client(
    base_url=BASE, timeout=60, cookies={"jeve_session": sid, "jeve_device": "x"}
)

r = c.get("/api/comparison")
print("=== /api/comparison ===", r.status_code)
if r.status_code == 200:
    b = r.json()
    s = b["summary"]
    print(f"角色 {s['count']} 个，合计净值 {s['net_worth']:,.0f}")
    print(f"  资产 {s['asset_value']:,.0f}  现金 {s['wallet']:,.0f}  现金占比 {s['cash_ratio']:.1%}")
    print(f"  最大角色占 {s['top_share']:.1%}")
    print()
    print(f"{'角色':<12}{'净值':>16}{'资产':>16}{'现金':>15}{'现金占比':>9}{'合同盈亏':>14}{'技能点':>12}")
    for d in b["data"]:
        cr = f"{d['cash_ratio']:.0%}" if d["cash_ratio"] is not None else "—"
        pnl = f"{d['contract_pnl']:+,.0f}" if d["contract_pnl"] is not None else "—"
        print(
            f"{d['name']:<12}{d['net_worth']:>16,.0f}{d['asset_value']:>16,.0f}"
            f"{(d['wallet'] or 0):>15,.0f}{cr:>9}{pnl:>14}{d['skill_points']:>12,}"
        )
else:
    print(r.text[:400])

print()
r2 = c.get("/api/skills")
print("=== /api/skills ===", r2.status_code)
if r2.status_code == 200:
    b2 = r2.json()
    print(f"技能 {b2['meta']['total']} 项，总技能点 {b2['summary']['total_sp']:,}")
    for g in b2["summary"]["by_group"][:5]:
        print(f"  {g['group']:<18} {g['skills']:>3} 项  {g['sp']:>14,} SP")
else:
    print(r2.text[:400])

db = SessionLocal()
db.execute(text("delete from user_sessions where id=:i"), {"i": sid})
db.commit()
db.close()