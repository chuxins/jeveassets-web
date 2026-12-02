"""看角色绑在哪台设备上。"""
import sqlite3

conn = sqlite3.connect("data/jeve.db")
rows = list(conn.execute("select id, name, device_id from characters order by id"))
if not rows:
    print("  （没有角色）")
for pk, name, dev in rows:
    print(f"  pk={pk:<3} {name:12} device={dev[:12] + '…' if dev else '未绑定'}")
conn.close()
