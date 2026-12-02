"""看指定角色的抓取状态和数据量。"""
import sqlite3
import sys

pk = int(sys.argv[1]) if len(sys.argv) > 1 else 5

conn = sqlite3.connect("data/jeve.db")
conn.row_factory = sqlite3.Row

name = conn.execute("select name from characters where id=?", (pk,)).fetchone()
print(f"角色 pk={pk} {name['name'] if name else '?'}\n")

print("=== 任务状态 ===")
rows = list(conn.execute(
    "select task_type,status,last_run,next_update,error from task_state "
    "where character_id=? order by task_type", (pk,)
))
if not rows:
    print("  （还没有任务记录）")
for r in rows:
    err = (r["error"] or "")[:50]
    print(f"  {r['task_type']:14} {r['status']:6} last={r['last_run'] or '-'}  {err}")

print("\n=== 数据量 ===")
for table in ("assets", "wallet_journal", "wallet_balances", "contracts", "asset_snapshots"):
    n = conn.execute(f"select count(*) from {table} where character_id=?", (pk,)).fetchone()[0]
    print(f"  {table:16} {n}")

print("\n=== 价格总行数 ===")
print(" ", conn.execute("select count(*) from prices").fetchone()[0])

conn.close()