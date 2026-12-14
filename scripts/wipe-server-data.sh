#!/bin/bash
# 把服务器实例清成「全新部署」：删掉所有真实 EVE 账号、token、资产与历史数据。
# 保留 SDE（item_types/locations）与公开市场价（prices），否则界面连物品名都没有。
# 执行前会把整库备份到 /tmp（项目目录外），出问题能还原。
set -euo pipefail
cd /srv/jeve-web

TS=$(date +%Y%m%d-%H%M%S)
echo "[wipe] 停止服务"
systemctl stop jeve-web

echo "[wipe] 备份整库到 /tmp/jeve-before-wipe-$TS.db.gz"
.venv/bin/python - "$TS" <<'PY'
import gzip, os, shutil, sqlite3, sys
ts = sys.argv[1]
src = sqlite3.connect("data/jeve.db")
tmp = "data/.wipe-snapshot.db"
dst = sqlite3.connect(tmp)
with dst:
    src.backup(dst)
dst.close()
src.close()
out = f"/tmp/jeve-before-wipe-{ts}.db.gz"
with open(tmp, "rb") as f, gzip.open(out, "wb", compresslevel=6) as g:
    shutil.copyfileobj(f, g)
os.remove(tmp)
print("  备份:", out, round(os.path.getsize(out) / 1024 / 1024, 1), "MB")
PY

echo "[wipe] 清空账号 / 角色 / 资产 / 历史"
.venv/bin/python - <<'PY'
import sqlite3

con = sqlite3.connect("data/jeve.db")
con.execute("PRAGMA foreign_keys=OFF")

# 顺序：先子表后父表，避免外键报错（外键已关，顺序只影响可读性）
order = [
    "asset_snapshot_items", "asset_snapshots",
    "contract_items", "contracts",
    "market_orders", "wallet_journal", "wallet_balances",
    "character_skills", "skill_queue", "killmail_losses",
    "assets", "task_state", "global_task_state", "update_jobs",
    "saved_views", "entity_names", "user_sessions", "characters", "users",
]
for table in order:
    try:
        removed = con.execute(f"DELETE FROM {table}").rowcount
    except sqlite3.OperationalError as exc:
        print(f"  {table:<24} 跳过（{exc}）")
        continue
    if removed:
        print(f"  {table:<24} -{removed}")

# 自定义价格是用户手填的，一并清掉；fuzzwork / sde 是公开数据，留着
custom = con.execute("DELETE FROM prices WHERE source = 'custom'").rowcount
if custom:
    print(f"  {'prices(custom)':<24} -{custom}")

con.commit()
con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
con.execute("VACUUM")
con.close()
print("  VACUUM 完成")
PY

echo "[wipe] 删除含旧数据的备份文件与日志"
rm -f data/jeve.db.bak-* 2>/dev/null || true
rm -rf logs 2>/dev/null || true
journalctl --rotate >/dev/null 2>&1 || true
journalctl --vacuum-time=1s >/dev/null 2>&1 || true

echo "[wipe] 打开自助注册（新实例没有账号，得能注册第一个）"
sed -i 's/^ALLOW_SIGNUP=.*/ALLOW_SIGNUP=1/' .env
grep -E '^ALLOW_SIGNUP=' .env

echo "[wipe] 启动服务"
systemctl start jeve-web
sleep 3
systemctl is-active jeve-web
curl -sS --max-time 5 http://127.0.0.1:5098/healthz; echo
echo "[wipe] 现在的 data/ 目录"
ls -lh data/
