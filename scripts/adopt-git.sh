#!/usr/bin/env bash
# 一次性：把已经在跑的 /srv/jeve-web 交给 git 管理。
#
# 现有文件里有 .env 和 data/（数据库、SDE），它们都在 .gitignore 里，
# 所以 checkout 不会碰它们。代码本身和远端一致，覆盖没有损失。
#
# 只需要跑一次。之后部署走 deploy.sh。
set -euo pipefail

APP_DIR="/srv/jeve-web"
REPO="https://github.com/chuxins/jeveassets-web.git"

say() { printf '\033[36m[adopt]\033[0m %s\n' "$*"; }

cd "$APP_DIR"

if [ -d .git ]; then
    say "已经是 git 仓库，无需接管"
    git log -1 --format='    %h %s'
    exit 0
fi

say "确认关键文件存在"
for f in .env data/jeve.db app/main.py; do
    [ -e "$f" ] && say "  ✓ $f" || say "  ! $f（缺失，继续）"
done

say "备份 .env 和 data/ 目录清单（只记录，不动文件）"
ls -la .env > /tmp/jeve-web.adopt-backup.txt 2>/dev/null || true
du -sh data >> /tmp/jeve-web.adopt-backup.txt 2>/dev/null || true

say "初始化仓库并指向 $REPO"
git init -q
git remote add origin "$REPO"
git fetch --quiet origin main

say "把工作区对齐到 origin/main（.env / data/ 不受影响）"
git checkout -q -f -B main origin/main

say "结果"
git log -1 --format='    版本 %h %s'
say "被跟踪的文件数：$(git ls-files | wc -l)"
say "忽略的文件（确认 .env 和 data 还在）："
git status --ignored --short | head -10 | sed 's/^/    /' || true

say "完成。以后部署用：bash $APP_DIR/deploy.sh"