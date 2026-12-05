"""资产查询：分页/排序/汇总/筛选，全部下推到 SQL（对应上游 MyAsset 列表 + 表格模型）。

价格表达式说明：
    优先取 prices 表里 source 优先级最高的价（custom > market > sde），
    再退回 item_types.base_price，最后 0——与 valuation.resolve_unit_price 一致。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable, Sequence

from sqlalchemy import Select, and_, case, false, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.db import utcnow
from app.models import Asset, Character, ItemType, Location, Price
from app.services import valuation
from app.services.filter import compile_filter, parse, quick_search
from app.services.i18n import zh_category, zh_flag, zh_security, zh_tech

SORTABLE: dict[str, Any] = {}

# 价格来源 → 中文标签；前端要能一眼看出「这个数是不是估的」
# 只看真实市价的价格源（不含 sde 兜底行）——蓝图用它判断「有没有市价」
MARKET_SOURCES = ("custom", "fuzzwork", "janice")

PRICE_SOURCE_ZH: dict[str, str] = {
    "custom": "自定义价",
    "fuzzwork": "市场价",
    "janice": "Janice 估价",
    "sde": "SDE 底价",
    "no_market": "无市价",
    "base": "基础价",
    "none": "无报价",
}


def _source_priority():
    return case(
        (Price.source == "custom", 0),
        (Price.source.in_(("fuzzwork", "janice")), 1),
        else_=2,
    )


# 卖价缺失时先退到同档买价，再退 SDE 底价。
#
# 只挂买单、没有卖单的东西（新矿石、回收料、冷门杂货）在 sell_* 模式下取不到价，
# 直接跌到 SDE 底价会离谱——实测 克里石（4级）底价 399,926，而真实买单价只有 201，
# 3265 单位因此被估成 13 亿（实际约 65 万）。同档买价才是「现在能卖掉的价格」。
SELL_TO_BUY_MODE = {
    "sell_max": "buy_max",
    "sell_avg": "buy_avg",
    "sell_median": "buy_median",
    "sell_pct": "buy_pct",
}


def _mode_price_scalar(mode: str, item_type, sources: Sequence[str] | None = None):
    it = item_type
    stmt = select(Price.price).where(Price.type_id == it.type_id, Price.mode == mode)
    if sources:
        stmt = stmt.where(Price.source.in_(tuple(sources)))
    return stmt.order_by(_source_priority(), Price.price.desc()).limit(1).scalar_subquery()


def _mode_source_scalar(mode: str, item_type, sources: Sequence[str] | None = None):
    it = item_type
    stmt = select(Price.source).where(Price.type_id == it.type_id, Price.mode == mode)
    if sources:
        stmt = stmt.where(Price.source.in_(tuple(sources)))
    return stmt.order_by(_source_priority(), Price.price.desc()).limit(1).scalar_subquery()


def _buy_fallback_allowed(item_type):
    """按品类判断是否允许用买价顶替（原料可以，舰船/建筑不行）。"""
    return func.coalesce(item_type.category_name, "").in_(valuation.buy_fallback_category_list())


def _sell_buy_chain(mode: str, item_type, build, sources: Sequence[str] | None = None):
    """卖价 → 同档买价（可选限制来源）。

    `prices` 表里还留着 `source='sde'` 的兜底行，所以「有没有 sell_avg」这个判断
    本身不可靠：只要有一条 sde 卖价行，就会一直被当成「有卖价」，买价永远轮不到。
    实测 克里石（4级）：sde 卖价行 399,926，真实买单价 201。
    """
    buy_mode = SELL_TO_BUY_MODE.get(mode)
    primary = build(mode, item_type, sources)
    if not buy_mode:
        return primary
    buy = build(buy_mode, item_type, sources)
    # 原料/消耗品走买价；蓝图/深渊/杂项本来就不吃底价，真实买价当然可以用。
    # 舰船/建筑不在此列——低买价挂单会把昂贵船体严重低估。
    allowed = or_(_buy_fallback_allowed(item_type), _no_fallback_condition(item_type))
    return case((allowed, func.coalesce(primary, buy)), else_=primary)


def price_scalar(mode: str = valuation.DEFAULT_MODE, item_type=None):
    """单值价格标量子查询：市价卖价 → 市价买价 → 任意卖价（含 sde 兜底行）。

    item_type 可传别名——子查询里必须指向自己那份 item_types 关联，
    否则会把主查询的 ItemType 拖进来形成笛卡尔积（几十秒跑不完）。
    """
    it = ItemType if item_type is None else item_type
    return func.coalesce(
        _sell_buy_chain(mode, it, _mode_price_scalar, MARKET_SOURCES),
        _mode_price_scalar(mode, it),
    )


def price_source_scalar(mode: str = valuation.DEFAULT_MODE, item_type=None):
    it = ItemType if item_type is None else item_type
    chain = func.coalesce(
        _sell_buy_chain(mode, it, _mode_source_scalar, MARKET_SOURCES),
        _mode_source_scalar(mode, it),
    )
    return case(
        # 蓝图/深渊/杂项没有市价 → no_market，前端显示「无市价」
        (
            _no_fallback_condition(it),
            func.coalesce(_sell_buy_chain(mode, it, _mode_source_scalar, MARKET_SOURCES),
                          valuation.NO_MARKET_SOURCE),
        ),
        else_=chain,
    )


def market_price_scalar(mode: str = valuation.DEFAULT_MODE, item_type=None):
    """只取真实市价（custom / fuzzwork / janice），排除 prices 表里 source='sde' 的兜底行。"""
    it = ItemType if item_type is None else item_type
    return _sell_buy_chain(mode, it, _mode_price_scalar, MARKET_SOURCES)


def market_source_scalar(mode: str = valuation.DEFAULT_MODE, item_type=None):
    it = ItemType if item_type is None else item_type
    return _sell_buy_chain(mode, it, _mode_source_scalar, MARKET_SOURCES)


def _no_fallback_condition(item_type):
    """蓝图 / 深渊 / 杂项：没有真实市价就不估，不拿 SDE 底价兜底。

    名单来自配置（`NO_FALLBACK_CATEGORIES` / `NO_FALLBACK_TECHS`），
    两种命中方式：品类（Blueprint、SKINs…）或档次（Abyssal）。
    """
    categories = valuation.no_fallback_category_list()
    techs = valuation.no_fallback_tech_list()
    conditions = []
    if categories:
        conditions.append(func.coalesce(item_type.category_name, "").in_(categories))
    if techs:
        conditions.append(func.coalesce(item_type.tech, "").in_(techs))
    return or_(*conditions) if conditions else false()


def unit_price_expr(mode: str = valuation.DEFAULT_MODE, item_type=None):
    it = ItemType if item_type is None else item_type
    return case(
        # 蓝图/深渊/杂项：只认市价，没有就 0（而不是 base_price）
        (
            _no_fallback_condition(it),
            func.coalesce(market_price_scalar(mode, it), 0.0),
        ),
        else_=func.coalesce(price_scalar(mode, it), it.base_price, 0.0),
    )


def value_expr(mode: str = valuation.DEFAULT_MODE, asset=None, item_type=None):
    a = Asset if asset is None else asset
    return a.quantity * unit_price_expr(mode, item_type)


# 排序白名单：列 key → SQL 表达式（禁止前端直接传列名）
def sort_expressions(mode: str) -> dict[str, Any]:
    return {
        "name": func.lower(zh_item_name()),
        "category": ItemType.category_name,
        "group": func.lower(zh_group_name()),
        "tech": ItemType.tech,
        "owner": Character.name,
        "location": func.lower(zh_location_name()),
        "region": func.lower(zh_region_name()),
        "security": Location.security,
        "quantity": Asset.quantity,
        "volume": ItemType.volume,
        "value": value_expr(mode),
        "type_id": Asset.type_id,
        "item_id": Asset.item_id,
        "flag": Asset.location_flag,
    }


@dataclass
class AssetQuery:
    character_ids: Sequence[int]
    search: str | None = None
    filter_tree: dict[str, Any] | None = None
    category: str | None = None
    group: str | None = None
    location_id: int | None = None
    # 装备档次：Faction / Deadspace / Officer / Tech II ...（SDE 的 tech 字段）
    tech: Sequence[str] | None = None
    # 折叠：只显示顶层（舰船/容器），子项用 children_count / children_value 摘要
    collapse: bool = True
    # 展开指定的船/容器：只看它的子项
    root_id: int | None = None
    min_value: float | None = None
    max_value: float | None = None
    mode: str = valuation.DEFAULT_MODE
    sort: str = "value"
    order: str = "desc"


def zh_item_name():
    """物品显示名：官方中文名优先，没有就退回英文。

    `item_types.name` 永远存英文（ESI/SDE 原文），中文名在 `name_zh`，
    由 type_names 任务按 ESI 的 `language=zh` 补齐。展示和搜索都走这里。
    """
    return func.coalesce(ItemType.name_zh, ItemType.name)


def zh_group_name():
    """组显示名：同上，中文优先。组的英文名来自 SDE，中文名来自 /universe/groups。"""
    return func.coalesce(ItemType.group_name_zh, ItemType.group_name)


def zh_location_name():
    """地点显示名：空间站名其实没有中文（ESI 返回的 zh 版仍是英文拼接串），
    `name_zh` 为空串表示「查过、没有中文」，所以用 nullif 把空串当缺失。"""
    return func.coalesce(func.nullif(Location.name_zh, ""), Location.name)


def zh_region_name():
    """星域显示名：Delve → 绝地之域。星域名是真翻译。"""
    return func.coalesce(func.nullif(Location.region_name_zh, ""), Location.region_name)


def zh_system_name():
    """星系显示名：Jita → 吉他。"""
    return func.coalesce(func.nullif(Location.system_name_zh, ""), Location.system_name)


def real_location_id():
    """资产真正所在地点的 id。
    东西在货柜/容器里时 ESI 给的 `location_id` 是**容器自己的 item_id**（64 位大数），
    拿它去 join 地点表只会得到一堆 `Unknown #1055...`。所以统一用
    `root_location_id`（顶层容器所在的空间站/建筑/星系）兜底。
    """
    return func.coalesce(Asset.root_location_id, Asset.location_id)


def _columns(mode: str):
    unit = unit_price_expr(mode)
    return [
        # 主键：`item_id` 在不同角色之间可能重复（唯一约束是 character_id + item_id），
        # 标签、自定义名这类写操作要靠它精确定位
        Asset.id.label("asset_id"),
        Asset.item_id,
        Asset.type_id,
        zh_item_name().label("name"),
        ItemType.category_name,
        zh_group_name().label("group_name"),
        ItemType.tech,
        Character.name.label("owner"),
        zh_location_name().label("location_name"),
        zh_region_name().label("region_name"),
        Location.security,
        Asset.location_flag,
        Asset.location_type,
        Asset.location_id,
        Asset.root_location_id,
        Asset.quantity,
        ItemType.volume,
        Asset.is_singleton,
        Asset.parent_id,
        Asset.depth,
        Asset.tags,
        unit.label("unit_price"),
        price_source_scalar(mode).label("price_source"),
    ]


def _children_agg(mode: str, character_ids: Sequence[int]):
    """每个根（舰船/容器）下装了多少子项、合计值多少。

    装配在舰船里的装备、货柜里的物资都是 depth>0 的行；平时和父行平铺在一起，
    列表很难看出「这艘船里到底有什么」。折叠视图靠这个聚合给父行加一行摘要。

    注意：子查询必须显式 join 自己那份 item_types，并把价格标量指向该别名，
    否则 SQLAlchemy 会把主查询的 ItemType 塞进 FROM，变成笛卡尔积。
    """
    child = aliased(Asset)
    child_type = aliased(ItemType)
    return (
        select(
            child.root_id.label("root_id"),
            func.count().label("child_count"),
            func.coalesce(
                func.sum(value_expr(mode, child, child_type)), 0.0
            ).label("child_value"),
        )
        .join(child_type, child_type.type_id == child.type_id, isouter=True)
        .where(
            child.depth > 0,
            child.root_id.is_not(None),
            child.character_id.in_(list(character_ids)),
        )
        .group_by(child.root_id)
        .subquery()
    )


def build_select(q: AssetQuery) -> Select:
    child = _children_agg(q.mode, q.character_ids)
    stmt = (
        select(
            *_columns(q.mode),
            func.coalesce(child.c.child_count, 0).label("children_count"),
            func.coalesce(child.c.child_value, 0.0).label("children_value"),
        )
        .join(ItemType, ItemType.type_id == Asset.type_id, isouter=True)
        .join(Character, Character.id == Asset.character_id)
        .join(Location, Location.location_id == real_location_id(), isouter=True)
        .outerjoin(child, child.c.root_id == Asset.item_id)
        .where(Asset.character_id.in_(list(q.character_ids)))
    )
    # 折叠：只看顶层（舰船 / 容器 / 散装），子项用摘要数字带出来
    if q.collapse:
        stmt = stmt.where(Asset.depth == 0)
    # 展开某一艘船/某个容器：只看它的子项
    if q.root_id:
        stmt = stmt.where(Asset.root_id == q.root_id, Asset.depth > 0)
    if q.category:
        stmt = stmt.where(ItemType.category_name == q.category)
    if q.group:
        stmt = stmt.where(zh_group_name() == q.group)
    if q.tech:
        stmt = stmt.where(ItemType.tech.in_(list(q.tech)))
    if q.location_id:
        stmt = stmt.where(real_location_id() == q.location_id)
    if q.search:
        stmt = stmt.where(quick_search(q.search))
    if q.filter_tree:
        stmt = stmt.where(compile_filter(parse(q.filter_tree)))
    if q.min_value is not None:
        stmt = stmt.where(value_expr(q.mode) >= q.min_value)
    if q.max_value is not None:
        stmt = stmt.where(value_expr(q.mode) <= q.max_value)
    return stmt


def count_assets(db: Session, q: AssetQuery) -> int:
    sub = build_select(q).subquery()
    return int(db.scalar(select(func.count()).select_from(sub)) or 0)


def _container_info(db: Session, character_ids: list[int], ids: set[int]) -> dict[int, str | None]:
    """查这些「容器 id」在不在个人资产里，在里面的话物品名是什么。

    返回的 key 集合就是「这个容器是你的资产」的集合；value 为 None 表示
    有这个 item_id 但物品类型查不到名字。
    """
    if not ids:
        return {}
    found: dict[int, str | None] = {}
    chunk = list(ids)[:500]
    stmt = (
        select(Asset.item_id, ItemType.name)
        .select_from(Asset)
        .join(ItemType, ItemType.type_id == Asset.type_id, isouter=True)
        .where(Asset.character_id.in_(character_ids), Asset.item_id.in_(chunk))
    )
    for item_id, name in db.execute(stmt):
        found[int(item_id)] = str(name) if name else None
    return found


def _place_label(real_id: int, location_type: str | None, containers: dict[int, str | None]) -> str:
    """地点列的可读文案。

    `location_type == "item"` 说明东西装在某个容器里，location_id 是容器的 item_id。
    分三种情况：
      1. 容器是自己的资产且有名字     → 集装箱（太空容器）
      2. 容器是自己的资产但类型查不到 → 容器 #id
      3. 容器根本不在个人资产里       → 外部容器 #id（通常是公司机库的柜子，
         ESI 只给你看里面有什么，不告诉你柜子叫什么）
    """
    if not real_id:
        return "（未识别地点）"
    if real_id in containers:
        name = containers[real_id]
        return f"{name}（容器）" if name else f"容器 #{real_id}"
    if location_type == "item":
        return f"外部容器 #{real_id}"
    return f"未识别地点 #{real_id}"


def _container_names(db: Session, character_ids: list[int], ids: set[int]) -> dict[int, str]:
    """兼容旧调用：只返回「有名字」的容器。新代码请用 _container_info。"""
    return {
        item_id: name
        for item_id, name in _container_info(db, character_ids, ids).items()
        if name
    }


def fetch_assets(db: Session, q: AssetQuery, page: int = 1, page_size: int = 50) -> list[dict[str, Any]]:
    stmt = build_select(q)
    exprs = sort_expressions(q.mode)
    sort_col = exprs.get(q.sort, exprs["value"])
    stmt = stmt.order_by(sort_col.desc() if q.order.lower() == "desc" else sort_col.asc())
    stmt = stmt.offset(max(0, (page - 1) * page_size)).limit(page_size)

    raw = list(db.execute(stmt))
    # 先在库里把「未解析地点」对应的容器查清楚（只查本页，代价很小）
    unresolved = {
        int(r._mapping["root_location_id"] or r._mapping["location_id"] or 0)
        for r in raw
        if not r._mapping["location_name"]
    }
    containers = _container_info(db, list(q.character_ids), unresolved - {0})

    rows: list[dict[str, Any]] = []
    for row in raw:
        mapping = row._mapping
        quantity = int(mapping["quantity"] or 0)
        unit = float(mapping["unit_price"] or 0.0)
        volume = float(mapping["volume"] or 0.0)
        category = mapping["category_name"]
        flag = mapping["location_flag"]
        source = mapping["price_source"] or ("base" if unit else "none")
        # root_location_id 才是真实地点；容器内物品落在不可见容器里时，只能给个说明
        real_id = int(mapping["root_location_id"] or mapping["location_id"] or 0)
        if mapping["location_name"]:
            location_name = mapping["location_name"]
        else:
            location_name = _place_label(real_id, mapping.get("location_type"), containers)
        rows.append(
            {
                "asset_id": int(mapping["asset_id"]),
                "item_id": mapping["item_id"],
                "type_id": mapping["type_id"],
                "name": mapping["name"] or f"Type #{mapping['type_id']}",
                "category": category,
                "category_label": zh_category(category),
                "group": mapping["group_name"],
                "group_label": mapping["group_name"] or "（未知组）",
                "tech": mapping["tech"],
                "tech_label": zh_tech(mapping["tech"]),
                "owner": mapping["owner"],
                "location": location_name,
                "region": mapping["region_name"],
                "security": mapping["security"],
                "security_label": zh_security(mapping["security"]),
                "location_flag": flag,
                "flag_label": zh_flag(flag),
                "quantity": quantity,
                "volume": volume,
                "volume_total": valuation.total_volume(quantity, volume),
                "unit_price": unit,
                "value": valuation.asset_value(quantity, unit),
                "price_source": source,
                "price_source_label": PRICE_SOURCE_ZH.get(source, source),
                "is_singleton": bool(mapping["is_singleton"]),
                "parent_id": mapping["parent_id"],
                "depth": int(mapping["depth"] or 0),
                "children_count": int(mapping["children_count"] or 0),
                "children_value": float(mapping["children_value"] or 0.0),
                "tags": mapping["tags"],
            }
        )
    return rows


def facets(db: Session, character_ids: Sequence[int], limit: int = 200) -> dict[str, list[dict[str, Any]]]:
    if not character_ids:
        return {"categories": [], "groups": [], "techs": [], "locations": [], "owners": []}
    ids = list(character_ids)

    def top(
        value_col,
        label_null: str,
        outer_model=None,
        onclause=None,
        labeler=None,
        label_col=None,
    ):
        """聚合出 value/label/count 三元组。

        `value` 是**给后端继续筛选用的原始标识**（品类英文名、地点 id、档次标识），
        `label` 才是给人看的中文。地点这里两者不同：value 必须是 location_id，
        否则前端把这个字符串当 id 传回 `location_id` 参数会直接 422。
        """
        cols = [value_col, func.count().label("n")]
        if label_col is not None:
            cols.append(label_col.label("lbl"))
        stmt = select(*cols).select_from(Asset)
        if outer_model is not None:
            stmt = stmt.join(outer_model, onclause, isouter=True)
        stmt = (
            stmt.where(Asset.character_id.in_(ids))
            .group_by(value_col)
            .order_by(func.count().desc())
            .limit(limit)
        )
        out: list[dict[str, Any]] = []
        for row in db.execute(stmt):
            if label_col is not None:
                value, count, raw_label = row
                label = str(raw_label) if raw_label else label_null
            else:
                value, count = row
                label = labeler(value) if labeler else (str(value) or label_null)
            if value is None:
                continue
            out.append({"value": value, "label": label, "count": int(count)})
        return out

    # value 保持英文（筛选/API 用），label 给中文（前端展示用）
    categories = top(
        ItemType.category_name, "（未知）", ItemType, ItemType.type_id == Asset.type_id, zh_category
    )
    groups = top(
        zh_group_name(), "（未知）", ItemType, ItemType.type_id == Asset.type_id
    )
    # 装备档次：势力 / 死亡空间 / 官员 / T2…… 挑高价值装备就靠它
    techs = top(
        ItemType.tech, "（未分级）", ItemType, ItemType.type_id == Asset.type_id, zh_tech
    )
    # 地点：value 必须是 location_id（前端拿它当筛选参数），label 才是中文名
    locations = top(
        real_location_id(),
        "（未解析地点）",
        Location,
        Location.location_id == real_location_id(),
        label_col=zh_location_name(),
    )
    # 未解析的地点都是容器（location_type=item），按「自己的容器 / 外部容器」分别标注
    unknown_ids = {x["value"] for x in locations if x["label"] == "（未解析地点）"}
    if unknown_ids:
        info = _container_info(db, ids, unknown_ids)
        for x in locations:
            if x["label"] == "（未解析地点）":
                x["label"] = _place_label(x["value"], "item", info)
    owners = top(Character.name, "（未知）", Character, Character.id == Asset.character_id)
    return {
        "categories": categories,
        "groups": groups,
        "techs": techs,
        "locations": locations,
        "owners": owners,
    }


def summary(db: Session, character_ids: Sequence[int], by: str = "category", mode: str = valuation.DEFAULT_MODE):
    """按类别/地点/角色汇总——上游 Overview 与 Values 页签的核心数字。"""
    if not character_ids:
        return {"total_value": 0.0, "total_items": 0, "total_volume": 0.0, "rows": []}

    ids = list(character_ids)
    value_col = value_expr(mode)
    volume_col = Asset.quantity * func.coalesce(ItemType.volume, 0.0)

    if by == "location":
        key_col, label_col = zh_location_name(), zh_location_name()
    elif by == "owner":
        key_col, label_col = Character.name, Character.name
    elif by == "group":
        key_col, label_col = zh_group_name(), zh_group_name()
    elif by == "tech":
        key_col, label_col = ItemType.tech, ItemType.tech
    else:
        key_col, label_col = ItemType.category_name, ItemType.category_name

    stmt = (
        select(
            key_col.label("key"),
            label_col.label("label"),
            func.count().label("items"),
            func.coalesce(func.sum(Asset.quantity), 0).label("quantity"),
            func.coalesce(func.sum(value_col), 0.0).label("value"),
            func.coalesce(func.sum(volume_col), 0.0).label("volume"),
        )
        .select_from(Asset)
        .join(ItemType, ItemType.type_id == Asset.type_id, isouter=True)
        .join(Character, Character.id == Asset.character_id)
        .join(Location, Location.location_id == real_location_id(), isouter=True)
        .where(Asset.character_id.in_(ids))
        .group_by(key_col)
        .order_by(func.sum(value_col).desc())
    )

    rows = []
    total_value = 0.0
    total_items = 0
    total_volume = 0.0
    for key, label, items, quantity, value, volume in db.execute(stmt):
        value = float(value or 0.0)
        total_value += value
        total_items += int(items or 0)
        total_volume += float(volume or 0.0)
        if by == "category":
            label_text = zh_category(key)
        elif by == "tech":
            label_text = zh_tech(key) or "（未分级）"
        else:
            label_text = str(label or "（未知）")
        rows.append(
            {
                "key": str(key or "（未知）"),
                "label": label_text,
                "items": int(items or 0),
                "quantity": int(quantity or 0),
                "value": value,
            }
        )
    for row in rows:
        row["share"] = valuation.share(row["value"], total_value)
    return {
        "total_value": total_value,
        "total_items": total_items,
        "total_volume": total_volume,
        "rows": rows,
    }


def iter_export_rows(db: Session, q: AssetQuery, chunk: int = 2000):
    """CSV 导出用：流式读取，避免一次性把 20 万行读进内存。导出给人看，所以全中文。"""
    stmt = build_select(q).order_by(value_expr(q.mode).desc())
    result = db.execute(stmt.execution_options(yield_per=chunk))
    # 容器名先一次性备好（一次 join 的事），否则流式过程中每行都要单独查
    unresolved = {
        int(t or 0)
        for (t,) in db.execute(
            select(Asset.root_location_id)
            .where(Asset.character_id.in_(list(q.character_ids)), Asset.root_location_id.is_not(None))
            .distinct()
        )
    }
    containers = _container_info(db, list(q.character_ids), unresolved - {0})

    def place(m) -> str:
        if m["location_name"]:
            return m["location_name"]
        real_id = int(m["root_location_id"] or m["location_id"] or 0)
        return _place_label(real_id, m["location_type"], containers)

    for row in result:
        m = row._mapping
        quantity = int(m["quantity"] or 0)
        unit = float(m["unit_price"] or 0.0)
        yield {
            "item_id": m["item_id"],
            "type_id": m["type_id"],
            "name": m["name"],
            "category": zh_category(m["category_name"]),
            "group": m["group_name"] or "",
            "tech": zh_tech(m["tech"]),
            "owner": m["owner"],
            "location": place(m),
            "region": m["region_name"] or "",
            "flag": zh_flag(m["location_flag"]),
            "security": m["security"],
            "quantity": quantity,
            "volume": float(m["volume"] or 0.0),
            "unit_price": unit,
            "value": valuation.asset_value(quantity, unit),
            "price_source": PRICE_SOURCE_ZH.get(m["price_source"] or "", m["price_source"] or ""),
        }


EXPORT_COLUMNS = [
    ("item_id", "物品ID"),
    ("type_id", "类型ID"),
    ("name", "名称"),
    ("category", "品类"),
    ("group", "组"),
    ("tech", "档次"),
    ("owner", "角色"),
    ("location", "地点"),
    ("region", "星域"),
    ("flag", "位置"),
    ("security", "安等级"),
    ("quantity", "数量"),
    ("volume", "单体积"),
    ("unit_price", "单价"),
    ("value", "总值"),
    ("price_source", "价格来源"),
]