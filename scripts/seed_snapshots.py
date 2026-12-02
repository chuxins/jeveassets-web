"""造几天历史快照，用来验证曲线渲染。

**这是演示数据**，不是真实历史——真实快照只能靠时间积累（每天调度器或你点「记一笔」）。
用 `--clear` 可以只删掉造出来的那些天，保留真实的今天。

用法：
    python scripts/seed_snapshots.py --days 30        # 往前补 30 天
    python scripts/seed_snapshots.py --clear          # 删掉今天之前的所有快照
"""
from __future__ import annotations

import argparse
import json
import math
import random
from datetime import timedelta

from sqlalchemy import delete, select

from app.db import SessionLocal, init_db, utcnow
from app.models import AssetSnapshot
from app.services import snapshot as snapshot_service


def main() -> int:
    parser = argparse.ArgumentParser(description="造历史快照（演示用）")
    parser.add_argument("--days", type=int, default=30, help="往前补多少天")
    parser.add_argument("--clear", action="store_true", help="删掉今天之前的快照")
    parser.add_argument("--seed", type=int, default=7, help="随机种子，保证可复现")
    args = parser.parse_args()

    init_db()
    db = SessionLocal()
    try:
        today = snapshot_service.day_key()

        if args.clear:
            n = db.execute(
                delete(AssetSnapshot).where(AssetSnapshot.day < today)
            ).rowcount or 0
            db.commit()
            print(f"删掉 {n} 条历史快照（今天的保留）")
            return 0

        # 先确保今天有一条真实的
        real = snapshot_service.take(db)
        if not real:
            print("当前没有资产，无法生成快照。先抓一次资产。")
            return 1

        rng = random.Random(args.seed)
        made = 0
        for result in real:
            base = result.total_value
            base_items = result.total_items
            # 用几个正弦叠加，看起来像「慢慢涨 + 有波动」，比纯随机自然
            for back in range(1, args.days + 1):
                day = today - timedelta(days=back)
                wave = (
                    math.sin(back / 5.5) * 0.035
                    + math.sin(back / 17.0) * 0.06
                    + rng.uniform(-0.012, 0.012)
                    - back * 0.0016  # 越往前越便宜，形成上涨趋势
                )
                value = base * (1 + wave)
                items = max(1, int(base_items * (1 + rng.uniform(-0.01, 0.01))))
                by_cat = [
                    {
                        "key": c["key"],
                        "label": c["label"],
                        "value": c["value"] * (1 + wave + rng.uniform(-0.03, 0.03)),
                        "items": c["items"],
                    }
                    for c in result.by_category
                ]
                existing = db.scalar(
                    select(AssetSnapshot).where(
                        AssetSnapshot.character_id == result.character_id,
                        AssetSnapshot.day == day,
                        AssetSnapshot.mode == result.mode,
                    )
                )
                row = existing or AssetSnapshot(
                    character_id=result.character_id, day=day, mode=result.mode
                )
                row.total_value = value
                row.total_items = items
                row.total_quantity = int(result.total_quantity * (1 + wave))
                row.total_volume = result.total_volume * (1 + wave)
                row.by_category_json = json.dumps(by_cat, ensure_ascii=False)
                row.created_at = utcnow()
                if existing is None:
                    db.add(row)
                made += 1
        db.commit()
        print(f"造了 {made} 条演示快照（往前 {args.days} 天）")
        print("曲线应该能看到了。想清掉用 --clear。")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())