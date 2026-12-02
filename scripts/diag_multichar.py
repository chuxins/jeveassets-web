"""多角色隔离诊断：造第二个角色，验证数据、任务、删除都不会串。"""
from __future__ import annotations

import json

from sqlalchemy import func, select

from app.db import SessionLocal, init_db, utcnow
from app.models import (
    Asset,
    AssetSnapshot,
    Character,
    ItemType,
    MarketOrder,
    TaskState,
    User,
    WalletBalance,
    WalletJournal,
)


def main() -> None:
    init_db()
    db = SessionLocal()
    try:
        # 找一个有资产的真实角色
        base = db.scalar(
            select(Character)
            .where(Character.invalid.is_(False), Character.access_token.is_not(None))
            .order_by(Character.id.desc())
        )
        if base is None:
            print("没有可用角色")
            return
        print(f"基准角色: {base.name} (pk={base.id}, char={base.character_id}, user={base.user_id})")

        # 造一个同 user 的兄弟角色
        twin_id = base.character_id + 1
        twin = db.scalar(select(Character).where(Character.character_id == twin_id))
        if twin is None:
            twin = Character(
                user_id=base.user_id,
                character_id=twin_id,
                name=f"{base.name}-alt",
                access_token="x",
                refresh_token="y",
                scopes_json=base.scopes_json,
            )
            db.add(twin)
            db.flush()
        print(f"姐妹角色: {twin.name} (pk={twin.id}, char={twin.character_id})")

        # 给它两条自己的资产（复用已有 type_id）
        types = [t for (t,) in db.execute(select(ItemType.type_id).limit(2))]
        db.query(Asset).filter(Asset.character_id == twin.id).delete()
        for i, tid in enumerate(types):
            db.add(
                Asset(
                    character_id=twin.id,
                    item_id=800000 + i,
                    type_id=tid,
                    location_id=60014945,
                    root_location_id=60014945,
                    quantity=10,
                    depth=0,
                )
            )
        db.add(WalletBalance(character_id=twin.id, balance=123.0))
        db.commit()
        print(f"  已造 {len(types)} 条资产 + 钱包 123 ISK")

        print("\n== 1. 数据隔离：各自的行数 ==")
        for c in (base, twin):
            n = db.scalar(select(func.count()).select_from(Asset).where(Asset.character_id == c.id))
            w = db.get(WalletBalance, c.id)
            print(f"  {c.name:14} 资产 {n:>5} 行 | 钱包 {(w.balance if w else None)}")

        print("\n== 2. 聚合：合计应等于两者之和 ==")
        ids = [base.id, twin.id]
        total = db.scalar(
            select(func.count()).select_from(Asset).where(Asset.character_id.in_(ids))
        )
        print(f"  两角色合计 {total} 行 = {base.name} + {twin.name}")

        print("\n== 3. 快照隔离：同一天两条记录 ==")
        from app.services import snapshot

        snapshot.take(db, ids)
        rows = list(
            db.scalars(
                select(AssetSnapshot).where(
                    AssetSnapshot.character_id.in_(ids), AssetSnapshot.day == snapshot.day_key()
                )
            )
        )
        for r in rows:
            print(f"  角色 {r.character_id}: 资产 {r.total_value:,.0f} | 现金 {r.wallet_balance}")

        print("\n== 4. 删除姐妹角色后，基准角色是否完好 ==")
        before = {
            "assets": db.scalar(
                select(func.count()).select_from(Asset).where(Asset.character_id == base.id)
            ),
            "wallet": db.get(WalletBalance, base.id).balance if db.get(WalletBalance, base.id) else None,
            "snapshots": db.scalar(
                select(func.count()).select_from(AssetSnapshot).where(
                    AssetSnapshot.character_id == base.id
                )
            ),
        }
        # 走跟路由一样的删除路径
        from sqlalchemy import delete

        db.execute(delete(Asset).where(Asset.character_id == twin.id))
        db.execute(delete(TaskState).where(TaskState.character_id == twin.id))
        db.delete(twin)
        db.commit()
        after = {
            "assets": db.scalar(
                select(func.count()).select_from(Asset).where(Asset.character_id == base.id)
            ),
            "wallet": db.get(WalletBalance, base.id).balance if db.get(WalletBalance, base.id) else None,
            "snapshots": db.scalar(
                select(func.count()).select_from(AssetSnapshot).where(
                    AssetSnapshot.character_id == base.id
                )
            ),
        }
        print(f"  删除前 {before}")
        print(f"  删除后 {after}")
        print(f"  基准角色完好: {before == after}")

        # 残留检查：姐妹角色还有残留数据吗
        left = {
            "assets": db.scalar(select(func.count()).select_from(Asset).where(Asset.character_id == twin.id)),
            "wallet": db.scalar(select(func.count()).select_from(WalletBalance).where(WalletBalance.character_id == twin.id)),
            "journal": db.scalar(select(func.count()).select_from(WalletJournal).where(WalletJournal.character_id == twin.id)),
            "orders": db.scalar(select(func.count()).select_from(MarketOrder).where(MarketOrder.character_id == twin.id)),
            "snapshots": db.scalar(select(func.count()).select_from(AssetSnapshot).where(AssetSnapshot.character_id == twin.id)),
        }
        print(f"  姐妹角色残留: {left}")
    finally:
        db.close()


if __name__ == "__main__":
    main()