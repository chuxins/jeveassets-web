#!/usr/bin/env bash
# 服务器侧部署：接收 Windows 打好的 tar 包，解压 + 迁移 + 重启。
#
#   bash /srv/jeve-web/deploy.sh /tmp/jeve-web.tar.gz <commit-sha>
#
# 为什么不在这里 git pull：这台机器连不上 github.com（TCP 443 被阻断，
# DNS 能解析但握手超时）。所以由 Windows 侧 git archive 打包后用 scp 送过来，
# GitHub 只作为代码备份与协作源，不参与服务器部署路径。
#
# 包里不含 .env 和 data/（它们在 .gitignore 里），解压不会覆盖配置和数据库。
set -euo pipefail

APP_DIR="/srv/jeve-web"
SERVICE="jeve-web"
VENV="$APP_DIR/.venv/bin"
TARBALL="${1:-/tmp/jeve-web.tar.gz}"
COMMIT="${2:-unknown}"

say()  { printf '\033[36m[deploy]\033[0m %s\n' "$*"; }
warn() { printf '\033[33m[deploy]\033[0m %s\n' "$*"; }
die()  { printf '\033[31m[deploy]\033[0m %s\n' "$*" >&2; exit 1; }

cd "$APP_DIR"

# ---- 0. 前置检查 ----
[ -f "$TARBALL" ] || die "找不到包：$TARBALL"
[ -x "$VENV/python" ] || die "找不到 venv：$VENV/python"

say "目标目录 $APP_DIR"
say "代码版本 $COMMIT"
say "包大小 $(du -h "$TARBALL" | cut -f1)"

# 确认包里没有敏感文件——不该有，但打包逻辑改过就该立刻发现
if tar -tzf "$TARBALL" | grep -qE '^(\.env$|\.env\.(bak|pre|local)|data/)'; then
    die "包里混进了 .env（或备份）或 data/，拒绝解压"
fi

# ---- 1. 记录依赖文件指纹（判断要不要 pip install）----
OLD_REQ="none"
[ -f requirements.txt ] && OLD_REQ=$(sha256sum requirements.txt | cut -d' ' -f1)
OLD_HEAD=""
[ -f .deployed-commit ] && OLD_HEAD=$(cat .deployed-commit)

if [ "$OLD_HEAD" = "$COMMIT" ] && [ "$COMMIT" != "unknown" ]; then
    say "线上已经是这个版本，仍然重解压并重启（幂等）"
fi

# ---- 2. 回滚点：备份将要被覆盖的关键文件 ----
BACKUP="/tmp/jeve-web.backup.$(date +%H%M%S)"
mkdir -p "$BACKUP"
for f in requirements.txt alembic.ini; do
    [ -f "$f" ] && cp -a "$f" "$BACKUP/" || true
done
[ -d migrations ] && cp -a migrations "$BACKUP/" || true
[ -d app ] && cp -a app "$BACKUP/" || true
say "回滚备份：$BACKUP"

# ---- 3. 解压 ----
say "解压 ..."
tar -xzf "$TARBALL" -C "$APP_DIR"

# 记下版本，方便下次比对和排查
echo "$COMMIT" > .deployed-commit

# ---- 4. 依赖变了才装 ----
NEW_REQ=$(sha256sum requirements.txt | cut -d' ' -f1)
if [ "$OLD_REQ" != "$NEW_REQ" ]; then
    say "requirements.txt 有变动，安装依赖 ..."
    "$VENV/pip" install -q -r requirements.txt || die "依赖安装失败"
else
    say "依赖未变，跳过 pip"
fi

# ---- 5. 数据库迁移 ----
say "应用数据库迁移 ..."
if ! "$VENV/python" -m alembic upgrade head 2>&1 | sed 's/^/    /'; then
    die "迁移失败，服务未重启（修复后手动 systemctl restart $SERVICE）"
fi

# ---- 6. 重启 ----
say "重启 $SERVICE ..."
systemctl restart "$SERVICE"
sleep 3

if ! systemctl is-active --quiet "$SERVICE"; then
    warn "服务没起来"
    journalctl -u "$SERVICE" -n 30 --no-pager || true
    die "部署失败，回滚：cp -a $BACKUP/* $APP_DIR/ && systemctl restart $SERVICE"
fi

# ---- 7. 健康检查 ----
for _ in 1 2 3 4 5; do
    if curl -fsS --max-time 3 http://127.0.0.1:5098/healthz >/dev/null 2>&1; then
        say "健康检查通过"
        curl -sS http://127.0.0.1:5098/healthz | sed 's/^/    /'
        echo
        say "部署完成：$COMMIT"
        # 只保留最近 5 个备份
        ls -dt /tmp/jeve-web.backup.* 2>/dev/null | tail -n +6 | xargs -r rm -rf
        exit 0
    fi
    sleep 2
done

warn "健康检查超时"
journalctl -u "$SERVICE" -n 20 --no-pager || true
exit 1