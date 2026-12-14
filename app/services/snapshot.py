"""资产快照：按天存汇总，用来回答「涨了还是亏了」。

设计取舍：
- **不存每一行资产**。20 万行 × 365 天 = 7300 万行，SQLite 撑不住，也没人看。
- 只存「角色 × 天 × 估值模式」一条汇总 + 按品类拆的明细 JSON。
  够画总估值曲线、够看哪个品类涨得多、够算日/周/月变化。
- 同一天重跑会覆盖（`uq_snapshot_char_day_mode`），不会因为多点几次「更新数据」就长出多条。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Sequence

from sqlalchemy import delete, false, func, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import utcnow
from app.services import killmail as km_service
from app.models import (
    Asset,
    AssetSnapshot,
    AssetSnapshotItem,
    Character,
    ItemType,
    Location,
    WalletBalance,
)
from app.services import valuation
from app.services.i18n import zh_category
from app.services.upsert import upsert

# 只保留这么多天，再久的自动删（一天一个角色一条，3500 条 ≈ 10 年）
KEEP_DAYS = 3650

# 明细保留期比汇总短得多：明细只用来回答「这次变动是哪几件东西」，
# 几百个物品 × 每天一条，留太久会把库撑大，而没人会翻一年前的单件差异。
DETAIL_KEEP_DAYS = 180

log = logging.getLogger(__name__)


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


def _aggregate_items(db: Session, character_id: int, mode: str) -> list[dict[str, Any]]:
    """把当前资产按「物品 × 真实地点」折叠成明细行。

    折叠而不是逐行存：同一件装备散在几个货柜里对「这次涨了多少」没有意义，
    按 type_id + 真实地点合并后行数从几万降到几百，按天存才现实。
    """
    from app.services.assets_query import value_expr

    real_location = func.coalesce(Asset.root_location_id, Asset.location_id, 0)
    stmt = (
        select(
            Asset.type_id.label("type_id"),
            real_location.label("loc"),
            func.coalesce(func.sum(Asset.quantity), 0).label("quantity"),
            func.coalesce(func.sum(value_expr(mode)), 0.0).label("value"),
        )
        .select_from(Asset)
        # 价格表达式引用了 item_types.base_price，必须显式 join，
        # 否则 SQLAlchemy 会把它塞进 FROM 变成笛卡尔积（见 assets_query 的注释）
        .join(ItemType, ItemType.type_id == Asset.type_id, isouter=True)
        .where(Asset.character_id == character_id)
        .group_by(Asset.type_id, real_location)
    )
    return [
        {
            "type_id": int(type_id),
            "root_location_id": int(loc or 0),
            "quantity": int(quantity or 0),
            "value": float(value or 0.0),
        }
        for type_id, loc, quantity, value in db.execute(stmt)
    ]


def take(
    db: Session, character_ids: Sequence[int] | None = None, mode: str | None = None
) -> list[SnapshotResult]:
    """给这些角色各存一份今天的快照。同一天重跑会覆盖。"""
    mode = mode or valuation.DEFAULT_MODE
    if not character_ids:
        character_ids = [c.id for c in db.scalars(select(Character))]
    results: list[SnapshotResult] = []
    for cid in character_ids:
        character = db.get(Character, int(cid))
        if character is None:
            continue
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
            # 归属账号 + EVE 角色 ID：角色删了再加回来，靠这两列把历史接上
            "user_id": character.user_id,
            "esi_character_id": character.character_id,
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
                "user_id",
                "esi_character_id",
                "total_value",
                "wallet_balance",
                "total_items",
                "total_quantity",
                "total_volume",
                "by_category_json",
                "created_at",
            ],
        )
        # 明细：同一天重跑整体替换，否则改过的资产会留下已经不存在的旧行
        db.execute(
            delete(AssetSnapshotItem).where(
                AssetSnapshotItem.character_id == result.character_id,
                AssetSnapshotItem.day == result.day,
                AssetSnapshotItem.mode == result.mode,
            )
        )
        db.add_all(
            [
                AssetSnapshotItem(
                    user_id=character.user_id,
                    esi_character_id=character.character_id,
                    character_id=result.character_id,
                    day=result.day,
                    mode=result.mode,
                    type_id=item["type_id"],
                    root_location_id=item["root_location_id"],
                    quantity=item["quantity"],
                    value=item["value"],
                )
                for item in _aggregate_items(db, result.character_id, mode)
            ]
        )
        results.append(result)
    db.commit()
    _prune(db)
    return results


def detach_character(db: Session, character: Character) -> int:
    """角色被删：快照留着，只把「当前绑定」解掉。

    快照的归属是账号（`user_id` + `esi_character_id`），`character_id` 只是
    缓存下来的角色行主键。删角色时如果不解绑，外键级联会把历史一起带走，
    「删了再加回同一个号」就接不上曲线了。
    """
    rows = int(
        db.execute(
            update(AssetSnapshot)
            .where(AssetSnapshot.character_id == character.id)
            .values(character_id=None)
        ).rowcount
        or 0
    )
    rows += int(
        db.execute(
            update(AssetSnapshotItem)
            .where(AssetSnapshotItem.character_id == character.id)
            .values(character_id=None)
        ).rowcount
        or 0
    )
    return rows


def rebind_character(db: Session, character: Character) -> int:
    """同一个 EVE 角色重新授权回同一个账号：把历史快照接回新的角色行。

    `characters` 表的主键是自增的，「删掉再加回来」会拿到新主键，而快照里
    记的是旧主键。这里按（账号, EVE 角色 ID）把无主的快照重新绑上。
    """
    rows = int(
        db.execute(
            update(AssetSnapshot)
            .where(
                AssetSnapshot.user_id == character.user_id,
                AssetSnapshot.esi_character_id == character.character_id,
                AssetSnapshot.character_id.is_(None),
            )
            .values(character_id=character.id)
        ).rowcount
        or 0
    )
    rows += int(
        db.execute(
            update(AssetSnapshotItem)
            .where(
                AssetSnapshotItem.user_id == character.user_id,
                AssetSnapshotItem.esi_character_id == character.character_id,
                AssetSnapshotItem.character_id.is_(None),
            )
            .values(character_id=character.id)
        ).rowcount
        or 0
    )
    if rows:
        log.info("快照回绑：角色 %s 接回 %s 条历史（账号 %s）", character.name, rows, character.user_id)
    return rows


def drop_for_account(db: Session, user_id: int, esi_character_id: int) -> int:
    """角色换到另一个账号：旧账号下的快照整体清掉，新账号从零开始记录。

    对应需求「若被添加到新邮箱则删除旧快照重新建立新快照」。旧账号如果还在用，
    它的曲线里不该再出现这个号的资产——那不是它的资产了。
    """
    rows = int(
        db.execute(
            delete(AssetSnapshot).where(
                AssetSnapshot.user_id == user_id,
                AssetSnapshot.esi_character_id == esi_character_id,
            )
        ).rowcount
        or 0
    )
    rows += int(
        db.execute(
            delete(AssetSnapshotItem).where(
                AssetSnapshotItem.user_id == user_id,
                AssetSnapshotItem.esi_character_id == esi_character_id,
            )
        ).rowcount
        or 0
    )
    if rows:
        log.info("快照清理：账号 %s 的 EVE 角色 %s 历史已删除（%s 条）", user_id, esi_character_id, rows)
    return rows


def _prune(db: Session) -> int:
    """删掉超期快照，避免无限增长。"""
    cutoff = day_key() - timedelta(days=KEEP_DAYS)
    stale = list(
        db.scalars(select(AssetSnapshot).where(AssetSnapshot.day < cutoff))
    )
    for row in stale:
        db.delete(row)

    # 明细走更短的保留期
    detail_cutoff = day_key() - timedelta(days=DETAIL_KEEP_DAYS)
    removed_items = db.execute(
        delete(AssetSnapshotItem).where(AssetSnapshotItem.day < detail_cutoff)
    ).rowcount or 0

    if stale or removed_items:
        db.commit()
    return len(stale) + int(removed_items)


def history(
    db: Session,
    character_ids: Sequence[int] | None = None,
    mode: str | None = None,
    days: int = 30,
) -> dict[str, Any]:
    """时间序列 + 变化对比，直接喂给前端画图。"""
    mode = mode or valuation.DEFAULT_MODE
    # 传了空的角色集合 = 当前设备一个角色都看不到。这时不能「不加过滤」，
    # 否则会把别的设备/别的账号的快照一起算进来。
    if character_ids is not None and not list(character_ids):
        return {
            "mode": mode,
            "days": days,
            "points": [],
            "latest": None,
            "change": {
                "current": 0.0,
                "previous": None,
                "delta": None,
                "percent": None,
                "since": None,
                "basis": "asset",
                "asset_current": 0.0,
                "asset_delta": None,
            },
        }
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


def _movement_key(row: AssetSnapshotItem) -> tuple[int, int, int]:
    return (row.character_id, row.type_id, row.root_location_id)


def _kind_label(quantity_prev: int, quantity_cur: int) -> str:
    if quantity_prev == 0:
        return "新增"
    if quantity_cur == 0:
        return "清空"
    if quantity_cur > quantity_prev:
        return "数量增加"
    if quantity_cur < quantity_prev:
        return "数量减少"
    return "仅价格变化"


def _snapshot_moment(db: Session, day: datetime, mode: str, character_ids: Sequence[int]) -> datetime:
    """那个快照实际是什么时候记的；取不到就退回当天 00:00。"""
    stmt = select(func.max(AssetSnapshot.created_at)).where(
        AssetSnapshot.day == day, AssetSnapshot.mode == mode
    )
    if character_ids:
        stmt = stmt.where(AssetSnapshot.character_id.in_(list(character_ids)))
    moment = db.scalar(stmt)
    return moment if isinstance(moment, datetime) else day


def movement_window(
    db: Session, character_ids: Sequence[int] | None, mode: str
) -> tuple[datetime | None, datetime | None]:
    """变动明细比较的窗口：(上一次快照时刻, 这次快照时刻)。

    和 `movement()` 用的是同一套「最近两个有快照的日子」，取不到就返回 (None, None)，
    调用方据此给出「攒够两天再看」的提示，而不是拿今天凑数。
    """
    ids = list(character_ids or [])
    day_stmt = select(AssetSnapshot.day).where(AssetSnapshot.mode == mode)
    if ids:
        day_stmt = day_stmt.where(AssetSnapshot.character_id.in_(ids))
    days = list(
        db.scalars(day_stmt.group_by(AssetSnapshot.day).order_by(AssetSnapshot.day.desc()).limit(2))
    )
    if len(days) < 2:
        return None, None
    return (
        _snapshot_moment(db, days[1], mode, ids),
        _snapshot_moment(db, days[0], mode, ids),
    )


def _merge_ship_losses(
    db: Session,
    rows: list[dict[str, Any]],
    character_ids: list[int],
    mode: str,
    since: datetime,
    until: datetime,
) -> int:
    """把「被击毁的船 + 船上装配」合并成一行，并挂上 KM。

    只看数量减少的舰船行；KM 里的装配清单按 type_id 找同类负变动行（同一角色），
    把金额和数量搬进舰船行、原行删掉——**只是搬家，合计不变**，所以明细加总
    仍然等于卡片上的总额差。
    """
    ship_rows = [
        row for row in rows
        if row.get("category") == "Ship" and row["quantity_delta"] < 0
    ]
    if not ship_rows:
        return 0
    # 不传角色集合表示「全部角色」（脚本/调度器路径），这里从结果行反推，
    # 否则会把「没有角色过滤」误判成「没有角色」，合并永远不触发。
    if not character_ids:
        character_ids = sorted({row["character_id"] for row in rows})

    characters = list(db.scalars(select(Character).where(Character.id.in_(character_ids))))
    since_moment = _snapshot_moment(db, since, mode, character_ids)
    until_moment = _snapshot_moment(db, until, mode, character_ids)
    try:
        km_service.sync_losses(db, characters, since_moment, until_moment)
        losses = km_service.losses_in_window(db, character_ids, since_moment, until_moment)
    except Exception as exc:  # noqa: BLE001  取不到 KM 只是少个链接
        log.warning("KM 合并跳过：%s", exc)
        return 0

    used: set[int] = set()
    absorbed_ids: set[int] = set()
    merged = 0

    for ship in ship_rows:
        candidates = [
            loss for loss in losses
            if loss.character_id == ship["character_id"]
            and loss.ship_type_id == ship["type_id"]
            and loss.killmail_id not in used
        ]
        if not candidates:
            continue
        loss = candidates[0]
        used.add(loss.killmail_id)
        try:
            fitted = json.loads(loss.fitted_json or "[]")
        except ValueError:
            fitted = []

        moved_value = 0.0
        moved_units = 0
        for item in fitted:
            remaining = int(item.get("quantity") or 0)
            type_id = int(item.get("type_id") or 0)
            if remaining <= 0 or not type_id:
                continue
            for row in rows:
                if remaining <= 0:
                    break
                if row is ship or id(row) in absorbed_ids:
                    continue
                if row["character_id"] != ship["character_id"] or row["type_id"] != type_id:
                    continue
                # 只吸收同一地点的行：货柜/别处仓库里的同型装备不是这条船的装配
                if row.get("root_location_id") != ship.get("root_location_id"):
                    continue
                if row["quantity_delta"] >= 0:
                    continue
                capacity = abs(row["quantity_delta"])
                take = min(remaining, capacity)
                if take <= 0:
                    continue
                share = take / capacity
                part_delta = row["delta"] * share
                ship["delta"] += part_delta
                ship["value_prev"] += row["value_prev"] * share
                ship["value_cur"] += row["value_cur"] * share
                # 不动船的「数量」列：装备件数和船不是同一个计量单位，
                # 合并件数只会让「25→5」这种数字看起来像亏了 20 条船
                row["delta"] -= part_delta
                row["quantity_delta"] += take
                row["quantity_cur"] = row["quantity_prev"] + row["quantity_delta"]
                moved_value += part_delta
                moved_units += take
                remaining -= take
                if abs(row["quantity_delta"]) < 1e-9:
                    absorbed_ids.add(id(row))

        ship["killmail"] = {
            "id": loss.killmail_id,
            "url": loss.url,
            "time": loss.killed_at.isoformat(timespec="seconds"),
            "total_value": loss.total_value,
            "fitted_count": moved_units,
            "fitted_value": moved_value,
        }
        ship["fitted_value"] = moved_value
        ship["fitted_count"] = moved_units
        ship["kind"] = "舰船损失"
        merged += 1

    if absorbed_ids:
        rows[:] = [row for row in rows if id(row) not in absorbed_ids]
    return merged


def movement(
    db: Session,
    character_ids: Sequence[int] | None = None,
    mode: str | None = None,
    limit: int = 200,
    with_killmails: bool | None = None,
) -> dict[str, Any]:
    """【较上次】卡片点开后看到的明细：哪几件东西让资产变了多少。

    比较的两天与 `_change()` 完全一致（最近两个有快照的日子），否则卡片上的
    「+128 亿」会和明细加总对不上，用户只会以为哪边算错了。

    变动拆成两段，相加等于总额差：

        delta = (qty_cur - qty_prev) * unit_prev + (unit_cur - unit_prev) * qty_cur
                └──── 数量影响 ────┘            └──── 价格影响 ────┘
    """
    mode = mode or valuation.DEFAULT_MODE
    limit = max(1, min(2000, int(limit or 200)))
    ids = [int(i) for i in character_ids] if character_ids else []
    no_scope = character_ids is not None and not ids

    day_stmt = select(AssetSnapshot.day).where(AssetSnapshot.mode == mode)
    if no_scope:
        day_stmt = day_stmt.where(false())
    if ids:
        day_stmt = day_stmt.where(AssetSnapshot.character_id.in_(ids))
    days = list(
        db.scalars(day_stmt.group_by(AssetSnapshot.day).order_by(AssetSnapshot.day.desc()).limit(2))
    )

    result: dict[str, Any] = {
        "mode": mode,
        "since": days[1].strftime("%Y-%m-%d") if len(days) > 1 else None,
        "until": days[0].strftime("%Y-%m-%d") if days else None,
        "rows": [],
        "price_only_rows": [],
        "row_count": 0,
        "price_only_count": 0,
        "limit": limit,
        "detail_available": False,
        "note": None,
        "totals": {},
    }
    if len(days) < 2:
        result["note"] = "至少要有两天快照才能比较。点「记一笔」攒够两天再看。"
        return result

    cur_day, prev_day = days[0], days[1]

    def load(day: datetime) -> dict[tuple[int, int, int], AssetSnapshotItem]:
        stmt = select(AssetSnapshotItem).where(
            AssetSnapshotItem.day == day, AssetSnapshotItem.mode == mode
        )
        if ids:
            stmt = stmt.where(AssetSnapshotItem.character_id.in_(ids))
        return {_movement_key(row): row for row in db.scalars(stmt)}

    cur, prev = load(cur_day), load(prev_day)
    # **两天都得有明细**才能算差异。只有一天有的话，另一边全被当成 0，
    # 结果是「整库都是新增 / 全部被清空」——数字看着像真的，其实全错。
    if not cur or not prev:
        missing = [
            day.strftime("%Y-%m-%d")
            for day, rows in ((prev_day, prev), (cur_day, cur))
            if not rows
        ]
        result["note"] = (
            f"{'、'.join(missing)} 的快照没有物品明细（明细从该功能上线后才开始记录），"
            "缺锚点就没法算差异。等这两天都有明细后再看。"
        )
        return result
    result["detail_available"] = True

    keys = set(cur) | set(prev)
    type_ids = {key[1] for key in keys}
    location_ids = {key[2] for key in keys} - {0}
    character_ids_involved = {key[0] for key in keys}

    names: dict[int, tuple[str, str | None]] = {}
    if type_ids:
        for type_id, name, category in db.execute(
            select(
                ItemType.type_id,
                func.coalesce(ItemType.name_zh, ItemType.name),
                ItemType.category_name,
            ).where(ItemType.type_id.in_(type_ids))
        ):
            names[int(type_id)] = (str(name or f"Type #{type_id}"), category)

    places: dict[int, str] = {}
    if location_ids:
        for location_id, name in db.execute(
            select(
                Location.location_id,
                func.coalesce(func.nullif(Location.name_zh, ""), Location.name),
            ).where(Location.location_id.in_(location_ids))
        ):
            if name:
                places[int(location_id)] = str(name)

    owners = {
        int(row.id): row.name
        for row in db.scalars(select(Character).where(Character.id.in_(character_ids_involved)))
    }

    rows: list[dict[str, Any]] = []
    for key in keys:
        character_id, type_id, location_id = key
        before, after = prev.get(key), cur.get(key)
        quantity_prev = int(before.quantity) if before else 0
        quantity_cur = int(after.quantity) if after else 0
        value_prev = float(before.value) if before else 0.0
        value_cur = float(after.value) if after else 0.0
        delta = value_cur - value_prev
        unit_prev = value_prev / quantity_prev if quantity_prev else 0.0
        unit_cur = value_cur / quantity_cur if quantity_cur else 0.0
        quantity_effect = (quantity_cur - quantity_prev) * unit_prev
        # 用减法取价格影响，保证「数量影响 + 价格影响」严格等于总额差
        price_effect = delta - quantity_effect
        if not delta and quantity_cur == quantity_prev:
            continue
        name, category = names.get(type_id, (f"Type #{type_id}", None))
        rows.append(
            {
                "character_id": character_id,
                "owner": owners.get(character_id, ""),
                "type_id": type_id,
                "name": name,
                "category": category,
                "category_label": zh_category(category),
                "root_location_id": location_id,
                "location": places.get(location_id) or (
                    f"地点 #{location_id}" if location_id else "未知地点"
                ),
                "quantity_prev": quantity_prev,
                "quantity_cur": quantity_cur,
                "quantity_delta": quantity_cur - quantity_prev,
                "unit_price_prev": unit_prev,
                "unit_price_cur": unit_cur,
                "value_prev": value_prev,
                "value_cur": value_cur,
                "delta": delta,
                "quantity_effect": quantity_effect,
                "price_effect": price_effect,
                "kind": _kind_label(quantity_prev, quantity_cur),
            }
        )

    # 舰船损失：把这条船的装配并进船的损失行，并挂 KM 链接
    if with_killmails is None:
        with_killmails = settings.killmail_enabled
    if with_killmails:
        merged = _merge_ship_losses(db, rows, character_ids=ids, mode=mode, since=prev_day, until=cur_day)
        if merged:
            result["killmail_merged"] = merged

    rows.sort(key=lambda row: (abs(row["delta"]), abs(row["quantity_delta"])), reverse=True)

    # 「仅价格变化」单独一栏：持仓没动、只是行情变了，默认不该抢走注意力。
    # 金额合计仍按**全部**行统计，所以折叠与否都不影响和卡片对账。
    quantity_rows = [row for row in rows if row["kind"] != "仅价格变化"]
    price_only_rows = [row for row in rows if row["kind"] == "仅价格变化"]
    result["row_count"] = len(rows)
    result["price_only_count"] = len(price_only_rows)
    result["rows"] = quantity_rows[:limit]
    result["price_only_rows"] = price_only_rows[:limit]

    def wallet_total(day: datetime) -> float | None:
        stmt = select(func.sum(AssetSnapshot.wallet_balance), func.count(AssetSnapshot.wallet_balance)).where(
            AssetSnapshot.day == day, AssetSnapshot.mode == mode
        )
        if ids:
            stmt = stmt.where(AssetSnapshot.character_id.in_(ids))
        total, count = db.execute(stmt).one()
        return float(total) if count else None

    wallet_prev, wallet_cur = wallet_total(prev_day), wallet_total(cur_day)
    result["totals"] = {
        "value_prev": sum(row["value_prev"] for row in rows),
        "value_cur": sum(row["value_cur"] for row in rows),
        "delta": sum(row["delta"] for row in rows),
        "quantity_effect": sum(row["quantity_effect"] for row in rows),
        "price_effect": sum(row["price_effect"] for row in rows),
        "wallet_prev": wallet_prev,
        "wallet_cur": wallet_cur,
        "wallet_delta": (
            wallet_cur - wallet_prev if wallet_prev is not None and wallet_cur is not None else None
        ),
    }
    return result


def category_delta(
    db: Session,
    character_ids: Sequence[int] | None = None,
    mode: str | None = None,
) -> list[dict[str, Any]]:
    """分品类对比最近两天，看哪个品类涨得最多。"""
    mode = mode or valuation.DEFAULT_MODE
    if character_ids is not None and not list(character_ids):
        return []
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
    "movement",
    "movement_window",
    "day_key",
    "history",
    "take",
]