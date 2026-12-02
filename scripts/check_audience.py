"""线上验证：未接单合同应显示「发布给谁」。"""
import httpx
from sqlalchemy import select, text

from app.db import SessionLocal
from app.models import Character, User, UserSession
from app.security import new_session_id

db = SessionLocal()
user = db.scalar(select(User).order_by(User.id))
chars = list(db.scalars(select(Character).where(Character.user_id == user.id)))
device = next((c.device_id for c in chars if c.device_id), None)
sid = new_session_id()
db.add(UserSession(id=sid, user_id=user.id, device_id=device, device_label="verify / audience"))
db.commit()
db.close()

c = httpx.Client(
    base_url="http://127.0.0.1:5098", timeout=30, cookies={"jeve_session": sid, "jeve_device": "x"}
)
rows = c.get("/api/contracts", params={"page_size": 100}).json()["data"]
pend = [r for r in rows if not r["counterparty"]]
shown = [r for r in pend if r["audience"]]

print(f"合同 {len(rows)} 条，无对手方 {len(pend)} 条，其中显示范围的 {len(shown)} 条\n")
print(f"{'合同ID':<13}{'状态':<9}{'avail':<11}{'audience':<12}{'detail'}")
for r in shown[:8]:
    print(
        f"{r['contract_id']:<13}{r['status_label']:<9}{str(r['availability']):<11}"
        f"{r['audience']:<12}{r['audience_detail']}"
    )

print("\n有对手方的（对照组）：")
for r in [x for x in rows if x["counterparty"]][:3]:
    print(f"  {r['contract_id']} role={r['role']:<9} 对方={r['counterparty']}")

db = SessionLocal()
db.execute(text("delete from user_sessions where id=:i"), {"i": sid})
db.commit()
db.close()