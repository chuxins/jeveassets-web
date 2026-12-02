"""诊断：真实登录后为什么没抓到资产。"""
from __future__ import annotations

import json

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Asset, Character, TaskState, UpdateJob, User
from app.security import decrypt_str


def mask(value: str | None, keep: int = 6) -> str:
    if not value:
        return "(空)"
    return value[:keep] + "…" + value[-4:] if len(value) > keep + 4 else value


def main() -> None:
    db = SessionLocal()
    try:
        print("== 用户 ==")
        for u in db.scalars(select(User)):
            print(f"  id={u.id} name={u.display_name}")

        print("== 角色 ==")
        chars = list(db.scalars(select(Character)))
        if not chars:
            print("  （一个都没有 —— 说明授权回调没成功写库）")
        for c in chars:
            n = db.scalar(select(func.count()).select_from(Asset).where(Asset.character_id == c.id))
            print(f"  id={c.id} char={c.character_id} name={c.name} user={c.user_id}")
            print(f"     corp={c.corporation_name} asset_rows={n} invalid={c.invalid}")
            print(f"     token_expires={c.token_expires}")
            print(f"     access={mask(decrypt_str(c.access_token))} refresh={mask(decrypt_str(c.refresh_token))}")
            try:
                scopes = json.loads(c.scopes_json or "[]")
            except ValueError:
                scopes = []
            print(f"     scopes={scopes}")
            print(f"     missing={c.missing_scopes}")

        print("== task_state ==")
        rows = list(db.scalars(select(TaskState)))
        if not rows:
            print("  （空 —— 说明没有任何任务跑过）")
        for t in rows:
            print(f"  char={t.character_id} {t.task_type}: status={t.status} "
                  f"last={t.last_run} next={t.next_update} err={str(t.error)[:120]}")

        print("== 最近的作业 ==")
        for j in db.scalars(select(UpdateJob).order_by(UpdateJob.created_at.desc()).limit(5)):
            print(f"  {j.id} status={j.status} origin={j.origin} char={j.character_id} "
                  f"tasks={j.tasks} created={j.created_at} finished={j.finished_at}")
            try:
                logs = json.loads(j.log or "[]")
            except ValueError:
                logs = []
            for line in logs[-12:]:
                print(f"     [{line.get('level')}] {str(line.get('message'))[:110]}")
    finally:
        db.close()


if __name__ == "__main__":
    main()