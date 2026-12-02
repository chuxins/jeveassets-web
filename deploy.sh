#!/usr/bin/env bash
# 服务器侧部署脚本：把代码更新到 GitHub 上的最新 main，然后重启服务。
#
#   bash /srv/jeve-web/deploy.sh          # 正常部署
#   bash /srv/jeve-web/deploy.sh --check  # 只看有没有新版本，不动服务
#
# 由 Windows 上的 scripts/deploy.ps1 通过 SSH 调用，也可以直接在服务器上跑。
set -euo pipefail

APP_DIR="/srv/jeve-web"
BRANCH="main"
SERVICE="jeve-web"
VENV="$APP_DIR/.venv/bin"

cd "$APP_DIR"

say() { printf '\033[36m[deploy]\033[0m %s\n' "$*"; }
warn() { printf '\033[33m[deploy]\033[0m %s\n' "$*"; }
die() { printf '\033[31m[deploy]\033[0m %s\n' "$*" >&2; exit 1; }

# ---- 0. 前置检查 ----
[ -d .git ] || die "$APP_DIR 不是 git 仓库，先跑一次 scripts/adopt-git.sh"
[ -x "$VENV/python" ] || die "找不到 venv：$VENV/python"

BEFORE=$(git rev-parse HEAD)
say "当前版本 $(git log -1 --format='%h %s' | cut -c1-70)"

# ---- 1. 拉取 ----
say "拉取 origin/$BRANCH ..."
git fetch --quiet origin "$BRANCH"
AFTER=$(git rev-parse "origin/$BRANCH")

if [ "$BEFORE" = "$AFTER" ]; then
    say "已是最新，无需部署"
    exit 0
fi

say "发现新版本 $(git log -1 --format='%h %s' "origin/$BRANCH" | cut -c1-70)"
CHANGED=$(git diff --name-only "$BEFORE" "$AFTER")
say "变更文件 $(echo "$CHANGED" | wc -l) 个"

if [ "${1:-}" = "--check" ]; then
    echo "$CHANGED" | sed 's/^/    /'
    exit 0
fi

# ---- 2. 记录回滚点 ----
say "回滚点：git reset --hard $BEFORE"
echo "$BEFORE" > /tmp/jeve-web.last-good

# ---- 3. 更新代码 ----
# 用 reset --hard 而不是 pull：服务器上不该有本地改动，
# 有的话也应该被丢弃（.env / data/ 在 .gitignore 里，不受影响）
git reset --hard --quiet "origin/$BRANCH"
say "代码已更新到 $(git rev-parse --short HEAD)"

# ---- 4. 依赖变了才装 ----
if echo "$CHANGED" | grep -qx 'requirements.txt'; then
    say "requirements.txt 有变动，安装依赖 ..."
    "$VENV/pip" install -q -r requirements.txt || die "依赖安装失败"
else
    say "依赖未变，跳过 pip"
fi

# ---- 5. 数据库迁移 ----
# 幂等：没有新迁移就是空操作。服务启动时也会跑一次，这里提前跑是为了
# 迁移失败时能立刻停下，而不是让 systemd 反复重启
say "应用数据库迁移 ..."
if ! "$VENV/python" -m alembic upgrade head 2>&1 | sed 's/^/    /'; then
    die "迁移失败，服务未重启（代码已是新版本，修复后手动重启）"
fi

# ---- 6. 重启 ----
say "重启 $SERVICE ..."
systemctl restart "$SERVICE"
sleep 3

if ! systemctl is-active --quiet "$SERVICE"; then
    warn "服务没起来，查看日志：journalctl -u $SERVICE -n 50"
    systemctl status "$SERVICE" --no-pager -l | head -20 || true
    die "部署失败"
fi

# ---- 7. 健康检查 ----
for i in 1 2 3 4 5; do
    if curl -fsS --max-time 3 http://127.0.0.1:5098/healthz >/dev/null 2>&1; then
        say "健康检查通过"
        curl -sS http://127.0.0.1:5098/healthz | sed 's/^/    /'
        echo
        say "部署完成 $(git log -1 --format='%h %s' | cut -c1-70)"
        exit 0
    fi
    sleep 2
done

warn "健康检查超时，服务在跑但 /healthz 不通"
journalctl -u "$SERVICE" -n 20 --no-pager || true
exit 1