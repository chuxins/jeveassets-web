"""资产快照：按天存汇总，用来回答「涨了还是亏了」。

设计取舍：
- **不存每一行资产**。20 万行 × 365 天 = 7300 万行，SQLite 撑不住，也没人看。
- 只存「角色 × 天 × 估值模式」一条汇总 + 按品类拆的明细 JSON。
  够画总估值曲线、够看哪个品类涨得多、够算日/周/月变化。
- 同一天重跑会覆盖（`uq_snapshot_char_day_mode`），不会因为多点几次「更新数据」就长出多条。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import utcnow
from app.models import Asset, AssetSnapshot, Character, ItemType, WalletBalance
from app.services import valuation
from app.services.i18n import zh_category
from app.services.upsert import upsert

# 只保留这么多天，再久的自动删（一天一个角色一条，3500 条 ≈ 10 年）
KEEP_DAYS = 3650


def day_key(moment: datetime | None = None) -> datetime:
    """归一到当天 00:00，作为快照的去重键。"""
    m = moment or utcnow()
    return m.replace(hour=0, minute=0, second=0, microsecond=0)


@dataclass
class SnapshotResult:
    character_id: int
    day: datetime
    mode: str
    total_value: float = 0.0
    wallet_balance: float | None = None
    total_items: int = 0
    total_quantity: int = 0
    total_volume: float = 0.0
    by_category: list[dict[str, Any]] = field(default_factory=list)
    created: bool = False

    @property
    def net_worth(self) -> float:
        """现金 + 资产。没钱包数据时退回只看资产。"""
        return self.total_value + (self.wallet_balance or 0.0)

    def as_text(self) -> str:
        base = (
            f"{self.total_value:,.0f} ISK / {self.total_items} 行 / "
            f"{len(self.by_category)} 品类"
        )
        if self.wallet_balance is not None:
            base += f"，净值 {self.net_worth:,.0f}"
        return base


def _aggregate(db: Session, character_id: int, mode: str) -> SnapshotResult:
    """从当前资产表算出这一天的汇总（一条 SQL 出总数，一条出分品类）。"""
    from app.services.assets_query import value_expr

    v = value_expr(mode)
    volume_col = Asset.quantity * func.coalesce(ItemType.volume, 0.0)

    base = (
        select(
            func.coalesce(func.sum(v), 0.0).label("value"),
            func.count().label("items"),
            func.coalesce(func.sum(Asset.quantity), 0).label("quantity"),
            func.coalesce(func.sum(volume_col), 0.0).label("volume"),
        )
        .select_from(Asset)
        .join(ItemType, ItemType.type_id == Asset.type_id, isouter=True)
        .where(Asset.character_id == character_id)
    )
    value, items, quantity, volume = db.execute(base).one()

    by_cat = (
        select(
            ItemType.category_name.label("key"),
            func.coalesce(func.sum(v), 0.0).label("value"),
            func.count().label("items"),
        )
        .select_from(Asset)
        .join(ItemType, ItemType.type_id == Asset.type_id, isouter=True)
        .where(Asset.character_id == character_id)
        .group_by(ItemType.category_name)
        .order_by(func.sum(v).desc())
    )
    rows = []
    for key, cat_value, cat_items in db.execute(by_cat):
        rows.append(
            {
                "key": key or "Unknown",
                "label": zh_category(key),
                "value": float(cat_value or 0.0),
                "items": int(cat_items or 0),
            }
        )

    return SnapshotResult(
        character_id=character_id,
        day=day_key(),
        mode=mode,
        total_value=float(value or 0.0),
        total_items=int(items or 0),
        total_quantity=int(quantity or 0),
        total_volume=float(volume or 0.0),
        by_category=rows,
    )


def take(
    db: Session, character_ids: Sequence[int] | None = None, mode: str | None = None
) -> list[SnapshotResult]:
    """给这些角色各存一份今天的快照。同一天重跑会覆盖。"""
    mode = mode or valuation.DEFAULT_MODE
    if not character_ids:
        character_ids = [c.id for c in db.scalars(select(Character))]
    results: list[SnapshotResult] = []
    for cid in character_ids:
        # 没资产的角色不记账，否则曲线里会多出一堆 0
        has_assets = db.scalar(
            select(func.count()).select_from(Asset).where(Asset.character_id == cid)
        )
        if not has_assets:
            continue
        result = _aggregate(db, int(cid), mode)
        # 钱包余额（没授权就留 None，净值按「等于资产」算）
        wallet = db.get(WalletBalance, int(cid))
        result.wallet_balance = float(wallet.balance) if wallet else None
        existed = db.scalar(
            select(AssetSnapshot).where(
                AssetSnapshot.character_id == result.character_id,
                AssetSnapshot.day == result.day,
                AssetSnapshot.mode == result.mode,
            )
        )
        result.created = existed is None
        row = {
            "character_id": result.character_id,
            "day": result.day,
            "mode": result.mode,
            "total_value": result.total_value,
            "wallet_balance": result.wallet_balance,
            "total_items": result.total_items,
            "total_quantity": result.total_quantity,
            "total_volume": result.total_volume,
            "by_category_json": json.dumps(result.by_category, ensure_ascii=False),
            "created_at": utcnow(),
        }
        upsert(
            db,
            AssetSnapshot,
            [row],
            index_elements=["character_id", "day", "mode"],
            update_fields=[
                "total_value",
                "wallet_balance",
                "total_items",
                "total_quantity",
                "total_volume",
                "by_category_json",
                "created_at",
            ],
        )
        results.append(result)
    db.commit()
    _prune(db)
    return results


def _prune(db: Session) -> int:
    """删掉超期快照，避免无限增长。"""
    cutoff = day_key() - timedelta(days=KEEP_DAYS)
    stale = list(
        db.scalars(select(AssetSnapshot).where(AssetSnapshot.day < cutoff))
    )
    for row in stale:
        db.delete(row)
    if stale:
        db.commit()
    return len(stale)


def history(
    db: Session,
    character_ids: Sequence[int] | None = None,
    mode: str | None = None,
    days: int = 30,
) -> dict[str, Any]:
    """时间序列 + 变化对比，直接喂给前端画图。"""
    mode = mode or valuation.DEFAULT_MODE
    since = day_key() - timedelta(days=max(1, days))
    stmt = (
        select(
            AssetSnapshot.day,
            func.sum(AssetSnapshot.total_value).label("value"),
            func.sum(AssetSnapshot.wallet_balance).label("wallet"),
            func.count(AssetSnapshot.wallet_balance).label("wallet_rows"),
            func.sum(AssetSnapshot.total_items).label("items"),
            func.sum(AssetSnapshot.total_quantity).label("quantity"),
            func.sum(AssetSnapshot.total_volume).label("volume"),
        )
        .where(AssetSnapshot.day >= since, AssetSnapshot.mode == mode)
        .group_by(AssetSnapshot.day)
        .order_by(AssetSnapshot.day)
    )
    if character_ids:
        stmt = stmt.where(AssetSnapshot.character_id.in_(list(character_ids)))

    points = []
    for day, value, wallet, wallet_rows, items, quantity, volume in db.execute(stmt):
        asset = float(value or 0.0)
        # 只要这天有一个角色有钱包记录，就认为现金数据可信
        cash = float(wallet) if wallet_rows else None
        points.append(
            {
                "day": day.strftime("%Y-%m-%d"),
                "value": asset,
                "wallet": cash,
                "net_worth": asset + (cash or 0.0),
                "has_wallet": bool(wallet_rows),
                "items": int(items or 0),
                "quantity": int(quantity or 0),
                "volume": float(volume or 0.0),
            }
        )

    latest = points[-1] if points else None
    change = _change(db, character_ids, mode)
    return {
        "mode": mode,
        "days": days,
        "points": points,
        "latest": latest,
        "change": change,
    }


def _change(
    db: Session, character_ids: Sequence[int] | None, mode: str
) -> dict[str, Any]:
    """和「上一个有记录的日子」比，算变化。

    口径要一致才能比：如果某天还没有钱包数据（`wallet_balance IS NULL`），
    那天的「净值」其实只是资产，直接和今天的净值相减会凭空多出一天的量
    （实测过：+188 亿、+128% 的假信号）。
    所以两天都有钱包数据才按净值比，否则退回按资产比，并用 `basis` 告诉前端。
    """
    net = func.sum(
        AssetSnapshot.total_value + func.coalesce(AssetSnapshot.wallet_balance, 0.0)
    )
    assets = func.sum(AssetSnapshot.total_value)
    wallet_rows = func.count(AssetSnapshot.wallet_balance)
    stmt = (
        select(AssetSnapshot.day, net, assets, wallet_rows)
        .where(AssetSnapshot.mode == mode)
        .group_by(AssetSnapshot.day)
        .order_by(AssetSnapshot.day.desc())
        .limit(2)
    )
    if character_ids:
        stmt = stmt.where(AssetSnapshot.character_id.in_(list(character_ids)))
    rows = list(db.execute(stmt))
    if len(rows) < 2:
        current = float(rows[0][1] or 0.0) if rows else 0.0
        return {
            "current": current,
            "previous": None,
            "delta": None,
            "percent": None,
            "since": None,
            "basis": "net" if (rows and rows[0][3]) else "asset",
            "asset_current": float(rows[0][2] or 0.0) if rows else 0.0,
            "asset_delta": None,
        }

    (cur_day, cur_net, cur_asset, cur_rows), (prev_day, prev_net, prev_asset, prev_rows) = rows
    cur_net, prev_net = float(cur_net or 0.0), float(prev_net or 0.0)
    cur_asset, prev_asset = float(cur_asset or 0.0), float(prev_asset or 0.0)

    # 两天都有钱包数据 → 净值可比；否则退回资产口径
    comparable = bool(cur_rows) and bool(prev_rows)
    if comparable:
        cur, prev = cur_net, prev_net
    else:
        cur, prev = cur_asset, prev_asset
    delta = cur - prev
    return {
        "current": cur,
        "previous": prev,
        "delta": delta,
        "percent": (delta / prev * 100.0) if prev else None,
        "since": prev_day.strftime("%Y-%m-%d"),
        "until": cur_day.strftime("%Y-%m-%d"),
        "basis": "net" if comparable else "asset",
        "asset_current": cur_asset,
        "asset_delta": cur_asset - prev_asset,
    }


def category_delta(
    db: Session,
    character_ids: Sequence[int] | None = None,
    mode: str | None = None,
) -> list[dict[str, Any]]:
    """分品类对比最近两天，看哪个品类涨得最多。"""
    mode = mode or valuation.DEFAULT_MODE
    stmt = (
        select(AssetSnapshot)
        .where(AssetSnapshot.mode == mode)
        .order_by(AssetSnapshot.day.desc())
        .limit(len(character_ids) * 2 if character_ids else 200)
    )
    if character_ids:
        stmt = stmt.where(AssetSnapshot.character_id.in_(list(character_ids)))
    snaps = list(db.scalars(stmt))
    if not snaps:
        return []

    days = sorted({s.day for s in snaps}, reverse=True)[:2]
    if len(days) < 2:
        return []
    cur_day, prev_day = days[0], days[1]

    def collect(target: datetime) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for s in snaps:
            if s.day != target:
                continue
            try:
                items = json.loads(s.by_category_json or "[]")
            except ValueError:
                continue
            for item in items:
                key = item.get("key") or "Unknown"
                slot = out.setdefault(
                    key,
                    {"key": key, "label": item.get("label") or key, "value": 0.0},
                )
                slot["value"] += float(item.get("value") or 0.0)
        return out

    before = collect(prev_day)
    after = collect(cur_day)
    rows = []
    for key in set(before) | set(after):
        cur = after.get(key, {}).get("value", 0.0)
        prev = before.get(key, {}).get("value", 0.0)
        rows.append(
            {
                "key": key,
                "label": (after.get(key) or before.get(key) or {}).get("label") or key,
                "current": cur,
                "previous": prev,
                "delta": cur - prev,
                "percent": ((cur - prev) / prev * 100.0) if prev else None,
            }
        )
    rows.sort(key=lambda r: abs(r["delta"]), reverse=True)
    return rows


__all__ = [
    "SnapshotResult",
    "category_delta",
    "day_key",
    "history",
    "take",
]