"""造演示钱包数据（余额 + 流水），用来在没有 esi-wallet 授权时验证界面。

**这是演示数据**。真实数据要授权 `esi-wallet.read_character_wallet.v1` 后重新登录。

用法：
    python scripts/seed_wallet_demo.py            # 注入
    python scripts/seed_wallet_demo.py --clear    # 删掉
"""
from __future__ import annotations

import argparse
import random
from datetime import timedelta

from sqlalchemy import delete, select

from app.db import SessionLocal, init_db, utcnow
from app.models import Character, MarketOrder, WalletBalance, WalletJournal

# 典型商人号一天的流水构成
TEMPLATES = [
    ("market_transaction", "市场交易", 1, 800_000_000),
    ("broker_fee", "中介费", -1, 30_000_000),
    ("transaction_tax", "交易税", -1, 25_000_000),
    ("market_escrow", "市场保证金", -1, 200_000_000),
    ("contract_price_payment", "合同收款", 1, 400_000_000),
    ("industry_job_tax", "工业税", -1, 8_000_000),
    ("repair_bill", "维修费", -1, 2_000_000),
    ("bounty_prizes", "赏金", 1, 15_000_000),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="造演示钱包数据")
    parser.add_argument("--clear", action="store_true", help="删掉演示数据")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--char", type=int, default=None, help="指定 Character.id，默认取有资产的第一个")
    args = parser.parse_args()

    init_db()
    db = SessionLocal()
    try:
        char = db.get(Character, args.char) if args.char else db.scalar(
            select(Character).where(Character.invalid.is_(False)).order_by(Character.id.desc())
        )
        if char is None:
            print("没有可用角色")
            return 1

        if args.clear:
            db.execute(delete(WalletJournal).where(WalletJournal.character_id == char.id))
            db.execute(delete(WalletBalance).where(WalletBalance.character_id == char.id))
            db.execute(delete(MarketOrder).where(MarketOrder.character_id == char.id))
            db.commit()
            print(f"已清空角色 {char.name} 的钱包演示数据")
            return 0

        rng = random.Random(11)
        now = utcnow()
        # 当前余额做大头，往前倒推每一笔
        balance = 8_300_000_000.0
        entries = []
        entry_id = 900_000_000_000
        for back in range(args.days, 0, -1):
            day = now - timedelta(days=back)
            for _ in range(rng.randint(1, 3)):
                ref, label, sign, scale = rng.choice(TEMPLATES)
                amount = sign * rng.uniform(0.3, 1.0) * scale
                when = day.replace(
                    hour=rng.randint(6, 22), minute=rng.randint(0, 59), second=rng.randint(0, 59)
                )
                entries.append(
                    {
                        "entry_id": entry_id,
                        "date": when,
                        "ref_type": ref,
                        "amount": amount,
                        "balance": 0.0,
                        "description": f"{label} · 演示",
                        "tax": abs(amount) * 0.02 if ref == "transaction_tax" else 0.0,
                    }
                )
                entry_id += 1

        # 按时间正序倒推余额，最后一行正好落到 balance
        entries.sort(key=lambda e: e["date"])
        running = balance - sum(e["amount"] for e in entries)
        for e in entries:
            running += e["amount"]
            e["balance"] = running

        for e in entries:
            db.add(
                WalletJournal(
                    character_id=char.id,
                    entry_id=e["entry_id"],
                    date=e["date"],
                    ref_type=e["ref_type"],
                    amount=e["amount"],
                    balance=e["balance"],
                    description=e["description"],
                    tax=e["tax"],
                    updated_at=now,
                )
            )

        wb = db.get(WalletBalance, char.id) or WalletBalance(character_id=char.id)
        wb.balance = balance
        wb.updated_at = now
        db.add(wb)
        db.commit()
        print(f"角色 {char.name}: 余额 {balance:,.0f} ISK，流水 {len(entries)} 条（最近 {args.days} 天）")
        print("这是演示数据，--clear 可清除")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())