"""CLI：建库、导入 SDE、生成演示数据、拉真实市价。

用法：
    python -m app.bootstrap --sde          # 只导入 SDE（items/locations）
    python -m app.bootstrap --mock         # 导入 SDE + 演示角色与资产
    python -m app.bootstrap --mock --reset # 重建演示资产
    python -m app.bootstrap --price        # 用资产里的物品去 Fuzzwork 拉真实市价
    python -m app.bootstrap --mock --price # 一条龙：SDE → 演示资产 → 真实市价
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from app.core.config import settings
from app.db import SessionLocal, init_db
from app.services import mock, sde


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="jeve-web 初始化工具")
    parser.add_argument("--sde", action="store_true", help="导入 SDE（items.xml / locations.xml）")
    parser.add_argument("--mock", action="store_true", help="生成演示角色与资产")
    parser.add_argument("--reset", action="store_true", help="重建演示资产（先删后建）")
    parser.add_argument("--price", action="store_true", help="从 Fuzzwork 拉真实市场价")
    parser.add_argument("--region", type=int, default=None, help="只用一个星域（默认按优先链降级）")
    parser.add_argument("--sde-dir", default=None, help="覆盖 SDE 目录")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    log = logging.getLogger("bootstrap")

    init_db()
    log.info("数据库: %s", settings.database_url)

    sde_dir = Path(args.sde_dir or settings.sde_dir) if (args.sde_dir or settings.sde_dir) else None

    db = SessionLocal()
    try:
        if args.sde or args.mock:
            if sde_dir and (sde_dir / sde.ITEMS_FILE).exists():
                items = sde.import_items(db, sde_dir)
                locs = sde.import_locations(db, sde_dir)
                prices = sde.sync_prices_from_sde(db)
                log.info("SDE 完成：物品 %s / 地点 %s / 兜底价 %s", items, locs, prices)
            else:
                log.warning("未找到 SDE（%s），跳过导入；表格将只有占位物品", sde_dir)

        if args.mock:
            info = mock.seed(db, force_reset=args.reset)
            log.info("Mock 完成：%s", info)

        if args.price:
            from app.services.price import refresh

            report = refresh(db, region_id=args.region)
            log.info("价格完成：%s", report.as_text())
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())