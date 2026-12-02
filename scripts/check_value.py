"""看估值分布：哪些行贡献了最大价值，价格来源占比。"""
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Asset, ItemType, Price


def main() -> None:
    from app.services.assets_query import AssetQuery, value_expr, unit_price_expr, price_source_scalar

    db = SessionLocal()
    try:
        q = AssetQuery(character_ids=[1], sort="value", order="desc")
        stmt = (
            select(
                Asset.type_id,
                ItemType.name,
                ItemType.category_name,
                Asset.quantity,
                unit_price_expr("sell_avg").label("unit"),
                price_source_scalar("sell_avg").label("src"),
                value_expr("sell_avg").label("val"),
            )
            .join(ItemType, ItemType.type_id == Asset.type_id, isouter=True)
            .where(Asset.character_id == 1)
            .order_by(value_expr("sell_avg").desc())
            .limit(8)
        )
        print("== 产值 Top 8 ==")
        for tid, name, cat, qty, unit, src, val in db.execute(stmt):
            print(f"  {name[:38]:38} qty={qty:>8} 单价={unit:>16,.0f} 来源={src or '-':9} 值={val:>18,.0f}")

        print("== 按价格来源汇总 ==")
        src = price_source_scalar("sell_avg")
        rows = db.execute(
            select(src.label("src"), func.count(), func.sum(value_expr("sell_avg")))
            .join(ItemType, ItemType.type_id == Asset.type_id, isouter=True)
            .where(Asset.character_id == 1)
            .group_by(src)
        )
        for s, n, v in rows:
            print(f"  {s or 'base':10} {n:>4} 行  合计 {v:>20,.0f} ISK")
    finally:
        db.close()


if __name__ == "__main__":
    main()