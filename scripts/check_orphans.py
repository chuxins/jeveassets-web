"""确认角色是否被删、有没有孤儿数据。"""
import sqlite3

conn = sqlite3.connect("data/jeve.db")
conn.row_factory = sqlite3.Row

print("=== characters 全部行 ===")
rows = list(conn.execute("select id, character_id, name, device_id, invalid from characters"))
if not rows:
    print("  （空）")
for r in rows:
    print(f"  pk={r['id']:<3} esi={r['character_id']:<12} {r['name']:12} invalid={r['invalid']}")

ids = {r["id"] for r in rows} or {-1}

print("\n=== 孤儿数据（character_id 已不存在）===")
for table in ("assets", "wallet_journal", "wallet_balances", "contracts", "asset_snapshots",
              "market_orders", "task_state"):
    placeholders = ",".join("?" * len(ids))
    n = conn.execute(
        f"select count(*) from {table} where character_id not in ({placeholders})", tuple(ids)
    ).fetchone()[0]
    print(f"  {table:16} {n}")

print("\n=== 各 character_id 的数据量（含已删除的）===")
for cid, n in conn.execute(
    "select character_id, count(*) from assets group by character_id order by character_id"
):
    print(f"  character_id={cid}  资产 {n}")

print("\n=== characters 表最大 id ===")
print(" ", conn.execute("select max(id) from characters").fetchone()[0])

conn.close()