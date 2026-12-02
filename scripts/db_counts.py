"""看库里现在有什么。"""
import sqlite3

conn = sqlite3.connect("data/jeve.db")
for table in ("item_types", "locations", "prices", "characters", "assets", "contracts"):
    try:
        n = conn.execute(f"select count(*) from {table}").fetchone()[0]
        print(f"{table:14} {n:>8}")
    except Exception as exc:  # noqa: BLE001
        print(f"{table:14} ERR {exc}")
conn.close()
