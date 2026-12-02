"""看最近的会话与角色绑定，登录测试用。"""
import sqlite3

conn = sqlite3.connect("data/jeve.db")
conn.row_factory = sqlite3.Row

print("=== 角色 → 设备 ===")
for r in conn.execute("select name, device_id, invalid from characters order by id"):
    dev = (r["device_id"][:12] + "…") if r["device_id"] else "未绑定"
    print(f"  {r['name']:12} {dev:16} invalid={r['invalid']}")

print("\n=== 最近 8 个会话 ===")
for r in conn.execute(
    "select device_id, device_label, ip, revoked_at, created_at "
    "from user_sessions order by created_at desc limit 8"
):
    dev = (r["device_id"] or "")[:12]
    flag = "已撤销" if r["revoked_at"] else "活跃"
    print(f"  {dev:14} {r['device_label']:20} {flag}  {r['created_at']}")

print("\n=== 活跃会话数 ===")
n = conn.execute("select count(*) from user_sessions where revoked_at is null").fetchone()[0]
print(f"  {n}")

conn.close()