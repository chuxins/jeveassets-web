"""验证合同「对方」列：应该是相对于我的对手方，不是创建人。"""
import httpx
from sqlalchemy import select, text

from app.db import SessionLocal
from app.models import Character, User, UserSession
from app.security import new_session_id

db = SessionLocal()
try:
    user = db.scalar(select(User).order_by(User.id))
    chars = list(db.scalars(select(Character).where(Character.user_id == user.id)))
    device = next((c.device_id for c in chars if c.device_id), None)
    if not device:
        print("角色都没绑设备，先登录一次")
        raise SystemExit(1)

    # 用角色实际所在的设备造会话，这样 user_characters 才看得到角色
    sid = new_session_id()
    db.add(
        UserSession(
            id=sid, user_id=user.id, device_id=device, device_label="verify / contract"
        )
    )
    db.commit()
finally:
    db.close()

c = httpx.Client(
    base_url="http://localhost", timeout=30, cookies={"jeve_session": sid, "jeve_device": "x"}
)
body = c.get("/api/contracts", params={"page_size": 100}).json()
rows = body["data"]
print(f"合同 {body['meta']['total']} 份（本设备可见）\n")

print(f"{'合同ID':<13}{'我的角色':<10}{'发布人':<16}{'接单人':<16}{'对方(新)':<16}{'标对?'}")
bad = 0
for r in rows[:15]:
    role = r["role"]
    expected = r["acceptor"] if role == "issuer" else (r["issuer"] if role == "acceptor" else None)
    got = r["counterparty"]
    ok = (expected or "") == (got or "") or (expected is None and got is None)
    if not ok:
        bad += 1
    mark = "✓" if ok else "✗"
    print(
        f"{r['contract_id']:<13}{role:<10}{str(r['issuer'])[:14]:<16}"
        f"{str(r['acceptor'])[:14]:<16}{str(got)[:14]:<16}{mark}"
    )

print(f"\n抽查 15 条，错 {bad} 条")

# 统计各角色分布，确认两种方向都覆盖到了
from collections import Counter

print("角色分布:", dict(Counter(r["role"] for r in rows)))

db = SessionLocal()
db.execute(text("delete from user_sessions where id=:i"), {"i": sid})
db.commit()
db.close()