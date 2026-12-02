"""对比「按类型全砍」和「按对手方判断」的差别。"""
import sys

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Character, User
from app.services.esi.getters.wallet import journal_stats


def main() -> int:
    db = SessionLocal()
    try:
        user = db.scalar(select(User).order_by(User.id))
        chars = list(db.scalars(select(Character).where(Character.user_id == user.id)))
        if not chars:
            print("没有角色")
            return 1

        ids = [c.id for c in chars]
        own = {c.id: c.character_id for c in chars}
        print(f"角色 {len(chars)} 个：{[c.name for c in chars]}")
        print(f"ESI id：{list(own.values())}\n")

        for days in (7, 30):
            old = journal_stats(db, ids, days=days, exclude_transfers=True, own_esi_ids=None)
            new = journal_stats(db, ids, days=days, exclude_transfers=True, own_esi_ids=own)
            raw = journal_stats(db, ids, days=days, exclude_transfers=False)
            print(f"=== 最近 {days} 天 ===")
            print(f"  不过滤         {raw['count']:>5} 笔  净 {raw['net']:>+18,.0f}")
            print(f"  旧：按类型全砍 {old['count']:>5} 笔  净 {old['net']:>+18,.0f}")
            print(
                f"  新：按对手方   {new['count']:>5} 笔  净 {new['net']:>+18,.0f}"
                f"   （剔除 {new['excluded_count']} 笔内部转账）"
            )
            diff = new["net"] - old["net"]
            print(f"  差额           {diff:>+18,.0f}  ← 旧实现误当成内部转账砍掉的部分")
            print()
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())