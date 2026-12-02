"""每台设备能看到哪些角色，以及各角色数据量。"""
import json
import sqlite3

conn = sqlite3.connect("data/jeve.db")
conn.row_factory = sqlite3.Row

# 设备 -> 角色
print("=== 设备 → 角色 ===")
devs: dict[str, list[str]] = {}
for r in conn.execute("select name, device_id, invalid from characters order by id"):
    devs.setdefault(r["device_id"] or "NULL", []).append(
        f"{r['name']}{'(invalid)' if r['invalid'] else ''}"
    )
for dev, names in devs.items():
    print(f"  {dev[:12]:14} → {names}")

# 设备 -> 会话数（含已撤销）
print("\n=== 设备 → 会话 ===")
for r in conn.execute(
    "select device_id, device_label, count(*) n, sum(revoked_at is null) active "
    "from user_sessions group by device_id"
):
    print(
        f"  {r['device_id'][:12]:14} {r['device_label']:18} "
        f"总 {r['n']:<3} 活跃 {r['active']}"
    )

# token 状态
print("\n=== token 状态 ===")
for r in conn.execute(
    "select name, length(access_token) a, length(refresh_token) rt, invalid, token_expires "
    "from characters order by id"
):
    print(
        f"  {r['name']:12} access={'有' if r['a'] else '空'} "
        f"refresh={'有' if r['rt'] else '空'} invalid={r['invalid']} expires={r['token_expires']}"
    )

# 数据量
print("\n=== 数据量 ===")
for pk, name in conn.execute("select id, name from characters order by id"):
    counts = {}
    for table in ("assets", "wallet_journal", "contracts", "asset_snapshots", "market_orders"):
        counts[table] = conn.execute(
            f"select count(*) from {table} where character_id=?", (pk,)
        ).fetchone()[0]
    print(f"  {name:12} {counts}")

conn.close()
