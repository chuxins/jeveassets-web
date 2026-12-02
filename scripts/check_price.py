"""临时诊断：缺价物品是什么、价格表分布。"""
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Asset, ItemType, Price

MISSING = [17908, 34221, 47481, 57000, 57242, 57269, 58853, 59190, 63608, 72867, 80342]


def main() -> None:
    db = SessionLocal()
    try:
        rows = {r.type_id: r for r in db.scalars(select(ItemType).where(ItemType.type_id.in_(MISSING)))}
        for tid in MISSING:
            r = rows.get(tid)
            if r is None:
                print(f"{tid}: 不在 SDE")
            else:
                print(f"{tid}: {r.name} | {r.category_name} | base={r.base_price}")
        print("---")
        print("资产里不同 type 数:", db.scalar(select(func.count(func.distinct(Asset.type_id)))))
        print("prices 行数:", db.scalar(select(func.count()).select_from(Price)))
        for src, n, lo, hi in db.execute(
            select(Price.source, func.count(), func.min(Price.price), func.max(Price.price)).group_by(Price.source)
        ):
            print(f"  {src}: {n} 行, {lo:.2f} ~ {hi:.2f}")
        print("---")
        for mode, n in db.execute(
            select(Price.mode, func.count()).where(Price.source == "fuzzwork").group_by(Price.mode)
        ):
            print(f"  {mode}: {n}")
    finally:
        db.close()


if __name__ == "__main__":
    main()