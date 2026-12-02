"""价格刷新：区域优先链 + 批量写库 + 覆盖率判定。

链路（对应上游 `PriceGetter` + `PriceRetriever` 的分工）：

    资产里用到的 type_id
        → 按 DEFAULT_REGIONS 顺序逐区域拉取
        → 每轮累计已覆盖的 type（凑够 coverage 阈值就停，省请求）
        → 一次 upsert 写 prices（mode 逐条展开，custom 永不覆盖）
        → 返回报告（覆盖多少、用了哪个区域、耗时）

拿不到价的物品保留旧行；一条都没有就什么都不写，避免把好价冲成 0。
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.db import utcnow
from app.models import Asset, Price
from app.services.price.base import (
    DEFAULT_REGIONS,
    FETCHABLE_MODES,
    REGION_NAMES,
    FUZZWORK,
    RegionQuote,
)
from app.services.price.fuzzwork import FuzzworkClient
from app.services.upsert import upsert

log = logging.getLogger(__name__)

Progress = Callable[[str, str], None] | None

# 覆盖到这个比例就停止降级（剩下的长尾物品用 SDE 兜底价即可）
DEFAULT_COVERAGE = 0.95
UPSERT_BATCH = 2000


@dataclass
class RefreshReport:
    source: str = FUZZWORK.key
    region_id: int = 0
    region_name: str = ""
    requested: int = 0
    covered: int = 0
    written: int = 0
    purged: int = 0
    elapsed: float = 0.0
    regions_tried: list[int] = field(default_factory=list)
    stale_types: int = 0

    @property
    def coverage(self) -> float:
        return (self.covered / self.requested) if self.requested else 0.0

    def as_text(self) -> str:
        base = (
            f"{self.region_name or self.region_id}：覆盖 {self.covered}/{self.requested}"
            f"（{self.coverage:.0%}），写入 {self.written} 行"
        )
        if self.purged:
            base += f"，清理陈旧 {self.purged} 行"
        return f"{base}，耗时 {self.elapsed:.1f}s"


def types_in_use(db: Session, character_ids: Sequence[int] | None = None) -> list[int]:
    """只抓资产里真正出现的 type，别去拉全宇宙几十万个物品。"""
    stmt = select(Asset.type_id).distinct()
    if character_ids:
        stmt = stmt.where(Asset.character_id.in_(list(character_ids)))
    return [int(row[0]) for row in db.execute(stmt)]


def _mode_rows(quotes: Sequence[RegionQuote], region_id: int, source: str, now: datetime) -> list[dict]:
    rows: list[dict] = []
    for quote in quotes:
        for mode in FETCHABLE_MODES:
            price = quote.prices.get(mode, 0.0)
            if price <= 0:
                continue
            rows.append(
                {
                    "type_id": quote.type_id,
                    "source": source,
                    "location_type": "region",
                    "location_id": region_id,
                    "mode": mode,
                    "price": round(price, 2),
                    "sell_volume": quote.sell_volume,
                    "buy_volume": quote.buy_volume,
                    "sell_orders": quote.sell_orders,
                    "buy_orders": quote.buy_orders,
                    "updated_at": now,
                }
            )
    return rows


def _write(db: Session, rows: list[dict]) -> int:
    if not rows:
        return 0
    upsert(
        db,
        Price,
        rows,
        index_elements=["type_id", "source", "location_type", "location_id", "mode"],
        update_fields=[
            "price",
            "sell_volume",
            "buy_volume",
            "sell_orders",
            "buy_orders",
            "updated_at",
        ],
        batch=UPSERT_BATCH,
    )
    return len(rows)


def refresh(
    db: Session,
    type_ids: Sequence[int] | None = None,
    region_id: int | None = None,
    source_key: str = FUZZWORK.key,
    coverage: float = DEFAULT_COVERAGE,
    progress: Progress = None,
    client: FuzzworkClient | None = None,
) -> RefreshReport:
    """拉一轮价格并写库。

    region_id 为空时按 DEFAULT_REGIONS 顺序降级，覆盖率达标即停。
    """
    started = utcnow()
    ids = list(type_ids) if type_ids is not None else types_in_use(db)
    report = RefreshReport(source=source_key, requested=len(ids))
    if not ids:
        if progress:
            progress("warn", "没有需要定价的物品（先抓资产）")
        return report

    regions = [region_id] if region_id else list(DEFAULT_REGIONS)
    # 同一区域同一物品可能出现在多个 mode 行里，这里用 type 集合判覆盖
    covered_types: set[int] = set()
    all_rows: list[dict] = []
    now = utcnow()

    own_client = client is None
    fetcher = client or FuzzworkClient(source_key=source_key)
    try:
        for region in regions:
            remaining = [t for t in ids if t not in covered_types]
            if not remaining:
                break
            if progress:
                progress("info", f"抓取 {REGION_NAMES.get(region, region)} 价格（{len(remaining)} 个物品）")
            try:
                quotes = fetcher.fetch(region, remaining, progress=progress)
            except Exception as exc:  # 单个区域失败就降级下一个
                log.warning("价格源 %s 失败：%s", region, exc)
                if progress:
                    progress("warn", f"{REGION_NAMES.get(region, region)} 拉取失败：{exc}")
                continue
            report.regions_tried.append(region)
            if not quotes:
                continue
            covered_types.update(q.type_id for q in quotes)
            all_rows.extend(_mode_rows(quotes, region, source_key, now))
            if report.region_id == 0:
                report.region_id = region
                report.region_name = REGION_NAMES.get(region, str(region))
            if len(covered_types) / len(ids) >= coverage:
                break
    finally:
        if own_client:
            fetcher.close()

    report.covered = len(covered_types)
    report.stale_types = len(ids) - report.covered

    # 全量刷新语义：先清掉这个源的全部旧行，再写入本轮结果。
    # 只清不写会把好价洗白，所以要求「有结果且覆盖过半」；不满足就保留旧数据。
    if all_rows and report.covered / max(1, len(ids)) >= 0.5:
        result = db.execute(delete(Price).where(Price.source == source_key))
        report.purged = int(result.rowcount or 0)
        db.flush()

    report.written = _write(db, all_rows)
    db.commit()
    report.elapsed = (utcnow() - started).total_seconds()
    if progress:
        level = "ok" if report.covered else "error"
        progress(level, f"价格刷新完成：{report.as_text()}")
    return report


def price_status(db: Session) -> dict:
    """给前端/接口看的价格健康度。"""
    total = int(db.scalar(select(func.count()).select_from(Price)) or 0)
    newest = db.scalar(select(func.max(Price.updated_at)))
    oldest = db.scalar(select(func.min(Price.updated_at)))
    by_source = [
        {"source": source, "rows": int(rows), "newest": newest_at}
        for source, rows, newest_at in db.execute(
            select(Price.source, func.count(), func.max(Price.updated_at)).group_by(Price.source)
        )
    ]
    aged = None
    if newest:
        aged = int((utcnow() - newest).total_seconds())
    return {
        "rows": total,
        "sources": by_source,
        "newest_at": newest,
        "oldest_at": oldest,
        "age_seconds": aged,
        "stale": bool(aged is not None and aged > FUZZWORK.default_ttl),
    }


def purge_custom(db: Session) -> int:
    """清掉自定义价（用户手工维护的那批），refresh 永远不碰它们。"""
    result = db.execute(delete(Price).where(Price.source == "custom"))
    db.commit()
    return int(result.rowcount or 0)


def stale_before(ttl_seconds: int) -> datetime:
    return utcnow() - timedelta(seconds=ttl_seconds)