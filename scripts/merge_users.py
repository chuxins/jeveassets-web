"""把散落在多个 User 下的角色合并到一个账号。

背景：旧的回调逻辑按角色名找 user，于是每登录一个 EVE 角色就新建一个 user，
两个角色永远看不到对方。现在改成单操作者模型，需要把历史数据并过来。

用法：
    python scripts/merge_users.py            # 查看会合并什么
    python scripts/merge_users.py --apply    # 真的合并
"""
from __future__ import annotations

import argparse

from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.models import Character, User


def main() -> int:
    parser = argparse.ArgumentParser(description="合并多 User 下的角色")
    parser.add_argument("--apply", action="store_true", help="实际执行（默认只预览）")
    parser.add_argument(
        "--target", type=int, default=None, help="合并到哪个 user id，默认角色最多的那个"
    )
    args = parser.parse_args()

    init_db()
    db = SessionLocal()
    try:
        users = list(db.scalars(select(User).order_by(User.id)))
        if not users:
            print("库里没有用户")
            return 0

        # 默认挑角色最多的那个当目标——那通常是你真正在用的账号
        counts = {
            u.id: len(list(db.scalars(select(Character).where(Character.user_id == u.id))))
            for u in users
        }
        target = (
            db.get(User, args.target)
            if args.target
            else max(users, key=lambda u: (counts.get(u.id, 0), -u.id))
        )
        if target is None:
            print(f"user {args.target} 不存在")
            return 1

        print(f"目标账号: id={target.id} {target.display_name}")
        print()
        moves = []
        for u in users:
            chars = list(db.scalars(select(Character).where(Character.user_id == u.id)))
            mark = "（目标）" if u.id == target.id else ""
            print(f"  user {u.id} {u.display_name} {mark}: {len(chars)} 个角色")
            for c in chars:
                print(f"      {c.name} ({c.character_id})")
                if u.id != target.id:
                    moves.append(c)

        if not moves:
            print("\n所有角色已经在同一个账号下，无需合并")
            return 0

        print(f"\n要合并 {len(moves)} 个角色到 user {target.id}")
        if not args.apply:
            print("这是预览。加 --apply 执行。")
            return 0

        for c in moves:
            c.user_id = target.id
        db.flush()

        # 清掉空出来的 user（没有角色、也不是目标）
        removed = 0
        for u in users:
            if u.id == target.id:
                continue
            left = db.scalar(select(Character).where(Character.user_id == u.id).limit(1))
            if left is None:
                db.delete(u)
                removed += 1
        db.commit()
        print(f"完成：角色已归并，删除 {removed} 个空用户")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())