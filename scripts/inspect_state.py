"""排查角色/设备/会话的实际状态。"""
import sqlite3

conn = sqlite3.connect("data/jeve.db")
conn.row_factory = sqlite3.Row

print("=== characters ===")
for r in conn.execute(
    "select id,user_id,character_id,name,device_id,invalid,added_at from characters order by id"
):
    dev = (r["device_id"] or "NULL")[:10]
    print(
        f"  pk={r['id']:<3} esi={r['character_id']:<12} name={r['name']:12} "
        f"user={r['user_id']} dev={dev} invalid={r['invalid']} added={r['added_at']}"
    )

print("\n=== users ===")
for r in conn.execute("select id,display_name from users"):
    print(f"  {r['id']}  {r['display_name']}")

print("\n=== sessions ===")
for r in conn.execute(
    "select user_id,device_id,device_label,revoked_at,created_at from user_sessions order by created_at"
):
    print(
        f"  user={r['user_id']} dev={(r['device_id'] or '')[:10]} "
        f"{r['device_label']:22} revoked={bool(r['revoked_at'])}  {r['created_at']}"
    )

print("\n=== 角色数据量 ===")
for pk, name in conn.execute("select id, name from characters order by id"):
    a = conn.execute("select count(*) from assets where character_id=?", (pk,)).fetchone()[0]
    w = conn.execute("select count(*) from wallet_journal where character_id=?", (pk,)).fetchone()[0]
    k = conn.execute("select count(*) from contracts where character_id=?", (pk,)).fetchone()[0]
    print(f"  {name:12} 资产 {a:<6} 流水 {w:<5} 合同 {k}")

conn.close()
