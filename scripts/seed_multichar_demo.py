"""临时造几个角色，用来预览多角色界面；`--clear` 只删这些假角色。

三种状态各造一个，能一次看到所有卡片样式：
    ok        正常
    degraded  有任务失败
    broken    token 失效（需要重新授权）

**安全边界**：假角色的特征是 `access_token == "x"`（真 token 是加密 JWT）。
`--clear` 只删这个特征的角色，绝不按「不是基准角色」来判断——
真实授权进来的角色也挂在同一个 user 下，按 user 删会误伤。
"""
from __future__ import annotations

import argparse

from sqlalchemy import delete, select

from app.db import SessionLocal, init_db
from app.models import Asset, AssetSnapshot, Character, MarketOrder, TaskState, WalletBalance, WalletJournal, ItemType

# 假角色的标记：造的时候统一写这个占位 token
DEMO_TOKEN = "x"

# (名字后缀, 资产估值权重, 条目数, 钱包倍率, 状态)
SAMPLES = [
    ("hauler", 420.0, 4, 3.0, "ok"),
    ("trader", 180.0, 3, 12.0, "degraded"),
    ("miner", 90.0, 2, None, "broken"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="临时多角色样本")
    parser.add_argument("--clear", action="store_true")
    args = parser.parse_args()

    init_db()
    db = SessionLocal()
    try:
        base = db.scalar(select(Character).where(Character.id == 2))
        if base is None:
            print("找不到基准角色")
            return 1

        if args.clear:
            # 只删本地造的假角色（token 是占位符），真实授权的一律不碰
            rows = list(
                db.scalars(select(Character).where(Character.access_token == DEMO_TOKEN))
            )
            for c in rows:
                for model in (Asset, TaskState, WalletBalance, WalletJournal, MarketOrder, AssetSnapshot):
                    db.execute(delete(model).where(model.character_id == c.id))
                db.delete(c)
                print(f"  删除假角色 {c.name} (esi={c.character_id})")
            db.commit()
            print(f"清掉 {len(rows)} 个假角色（真实角色未受影响）")
            return 0

        types = [t for (t,) in db.execute(select(ItemType.type_id).limit(8))]
        root = base.name.split("-")[0]
        for i, (suffix, val, n, wallet_mult, health) in enumerate(SAMPLES):
            name = f"{root}-{suffix}"
            cid = base.character_id + 100 + i
            c = db.scalar(select(Character).where(Character.character_id == cid))
            if c is None:
                c = Character(
                    user_id=base.user_id,
                    character_id=cid,
                    name=name,
                    access_token="x",
                    refresh_token="y",
                    scopes_json=base.scopes_json,
                    corporation_name="Demo Holding",
                )
                db.add(c)
                db.flush()
            else:
                c.name = name
            c.invalid = health == "broken"

            db.execute(delete(Asset).where(Asset.character_id == c.id))
            db.execute(delete(TaskState).where(TaskState.character_id == c.id))
            for j in range(n):
                db.add(
                    Asset(
                        character_id=c.id,
                        item_id=900000 + i * 10 + j,
                        type_id=types[(i + j) % len(types)],
                        location_id=60014945,
                        root_location_id=60014945,
                        quantity=int(val),
                        depth=0,
                    )
                )
            if wallet_mult is None:
                db.execute(delete(WalletBalance).where(WalletBalance.character_id == c.id))
            else:
                wallet = db.get(WalletBalance, c.id) or WalletBalance(character_id=c.id)
                wallet.balance = val * wallet_mult
                db.add(wallet)

            if health == "degraded":
                db.add(
                    TaskState(
                        character_id=c.id,
                        task_type="wallet",
                        status="error",
                        error="缺少授权（wallet 需要额外 scope）",
                    )
                )
            elif health == "broken":
                db.add(
                    TaskState(
                        character_id=c.id,
                        task_type="assets",
                        status="error",
                        error="token 请求失败 HTTP 400：invalid_grant",
                    )
                )
        db.commit()
        print(f"已造 {len(SAMPLES)} 个临时角色（ok / degraded / broken 各一）")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())