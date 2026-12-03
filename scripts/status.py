"""统一的状态查看工具，替代原先散落的 6 个脚本。

    python scripts/status.py                 # 全看
    python scripts/status.py tables          # 各表行数
    python scripts/status.py devices         # 设备 → 角色
    python scripts/status.py sessions        # 会话与撤销状态
    python scripts/status.py chars           # 角色 → 设备 + 数据量
    python scripts/status.py char chuxins1   # 单角色的任务状态和数据量

原来这几个各写一个文件：
    db_counts.py / device_bindings.py / inspect_devices.py
    inspect_state.py / watch_login.py / character_status.py
它们查的是同一批表，加字段就得改六处。

**别把这个文件叫 inspect.py**：`typing_extensions` 会 `import inspect`，
指向本文件就变成循环导入，报 "cannot import name 'func' from partially
initialized module 'sqlalchemy'"——报错和真实原因离得很远。
"""
from __future__ import annotations

import sys

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    Asset,
    AssetSnapshot,
    Character,
    CharacterSkill,
    Contract,
    MarketOrder,
    SkillQueueItem,
    TaskState,
    User,
    UserSession,
    WalletBalance,
    WalletJournal,
)

TABLES = (
    ("characters", Character),
    ("assets", Asset),
    ("wallet_balances", WalletBalance),
    ("wallet_journal", WalletJournal),
    ("market_orders", MarketOrder),
    ("contracts", Contract),
    ("asset_snapshots", AssetSnapshot),
    ("character_skills", CharacterSkill),
    ("skill_queue", SkillQueueItem),
    ("user_sessions", UserSession),
    ("task_state", TaskState),
)


def show_tables(db) -> None:
    print("=== 表行数 ===")
    for name, model in TABLES:
        n = db.scalar(select(func.count()).select_from(model))
        print(f"  {name:18} {n:>8}")


def show_devices(db) -> None:
    print("=== 设备 → 角色 ===")
    rows = db.execute(
        select(Character.device_id, Character.name, Character.invalid).order_by(
            Character.device_id, Character.name
        )
    ).all()
    if not rows:
        print("  （没有角色）")
        return
    grouped: dict[str, list[str]] = {}
    for dev, name, invalid in rows:
        key = (dev or "未绑定")[:12]
        grouped.setdefault(key, []).append(f"{name}{'*' if invalid else ''}")
    for dev, names in grouped.items():
        print(f"  {dev:16} {', '.join(names)}")
    print("  （* = invalid，token 失效但数据保留）")


def show_sessions(db) -> None:
    print("=== 最近会话 ===")
    rows = db.execute(
        select(UserSession).order_by(UserSession.created_at.desc()).limit(12)
    ).scalars()
    for s in rows:
        flag = "已撤销" if s.revoked_at else "活跃"
        print(
            f"  {(s.device_id or '')[:12]:14} {s.device_label or '':20} {flag}  {s.created_at}"
        )
    active = db.scalar(
        select(func.count()).select_from(UserSession).where(UserSession.revoked_at.is_(None))
    )
    print(f"  活跃会话总数: {active}")


def _count_for(db, model, char_id: int) -> int:
    return db.scalar(
        select(func.count()).select_from(model).where(model.character_id == char_id)
    )


def show_chars(db) -> None:
    print("=== 角色 → 设备 + 数据量 ===")
    header = f"{'角色':<14}{'设备':<14}{'资产':>7}{'流水':>7}{'合同':>6}{'技能':>7}{'invalid':>8}"
    print(header)
    for c in db.scalars(select(Character).order_by(Character.id)):
        print(
            f"{c.name:<14}{(c.device_id or '未绑定')[:12]:<14}"
            f"{_count_for(db, Asset, c.id):>7}"
            f"{_count_for(db, WalletJournal, c.id):>7}"
            f"{_count_for(db, Contract, c.id):>6}"
            f"{_count_for(db, CharacterSkill, c.id):>7}"
            f"{('是' if c.invalid else '否'):>8}"
        )


def show_character(db, name: str) -> None:
    c = db.scalar(select(Character).where(Character.name == name))
    if c is None:
        print(f"找不到角色 {name}")
        return
    print(
        f"角色 {c.name}  pk={c.id}  esi={c.character_id}  "
        f"device={(c.device_id or '未绑定')[:12]}"
    )
    print(f"  invalid={c.invalid}")

    print("\n  任务状态:")
    rows = list(
        db.scalars(
            select(TaskState).where(TaskState.character_id == c.id).order_by(TaskState.task_type)
        )
    )
    if not rows:
        print("    （没有记录）")
    for t in rows:
        print(f"    {t.task_type:14} {t.status:6} last={t.last_run}  {(t.error or '')[:50]}")

    print("\n  数据量:")
    for label, model in TABLES[1:6]:
        print(f"    {label:18} {_count_for(db, model, c.id):>8}")


def main() -> int:
    what = (sys.argv[1] if len(sys.argv) > 1 else "all").lower()
    db = SessionLocal()
    try:
        print(f"用户 {db.scalar(select(func.count()).select_from(User))} 个\n")

        if what in ("all", "tables"):
            show_tables(db)
            print()
        if what in ("all", "devices"):
            show_devices(db)
            print()
        if what in ("all", "sessions"):
            show_sessions(db)
            print()
        if what in ("all", "chars"):
            show_chars(db)
        if what == "char":
            if len(sys.argv) < 3:
                print("用法: status.py char <角色名>")
                return 1
            show_character(db, sys.argv[2])
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())