"""筛选树 → SQLAlchemy 条件（字段白名单 + 参数化，禁止拼接）。

与上游 gui/shared/filter/Filter + FilterMatcher 对应，但改成可序列化的 JSON 树，
以便放进 URL 和保存到 saved_filters 表。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import ColumnElement, and_, false, func, or_, true

from app.models import Asset, Character, ItemType, Location

# 物品名/组名/地点名筛选对准「你看到的那一列」：有中文名就用中文名，没有退回英文。
_item_name = func.coalesce(ItemType.name_zh, ItemType.name)
_group_name = func.coalesce(ItemType.group_name_zh, ItemType.group_name)
_location_name = func.coalesce(func.nullif(Location.name_zh, ""), Location.name)
_region_name = func.coalesce(func.nullif(Location.region_name_zh, ""), Location.region_name)
_system_name = func.coalesce(func.nullif(Location.system_name_zh, ""), Location.system_name)

# 字段白名单：key -> (列, 类型)
FIELD_COLUMNS: dict[str, tuple[ColumnElement, str]] = {
    "name": (_item_name, "string"),
    "category": (ItemType.category_name, "string"),
    "group": (_group_name, "string"),
    "tech": (ItemType.tech, "string"),
    "owner": (Character.name, "string"),
    "location": (_location_name, "string"),
    "region": (_region_name, "string"),
    "system": (_system_name, "string"),
    "security": (Location.security, "number"),
    "quantity": (Asset.quantity, "number"),
    "type_id": (Asset.type_id, "number"),
    "item_id": (Asset.item_id, "number"),
    "flag": (Asset.location_flag, "string"),
    "tags": (Asset.tags, "string"),
    "custom_name": (Asset.name_custom, "string"),
}

STRING_OPS = {"eq", "ne", "contains", "starts_with", "ends_with", "in"}
NUMBER_OPS = {"eq", "ne", "gt", "gte", "lt", "lte", "between", "in"}
LOGIC_OPS = {"and", "or", "not"}


class FilterError(ValueError):
    pass


@dataclass
class Leaf:
    field: str
    op: str
    value: Any


@dataclass
class Group:
    op: str
    children: list["Leaf | Group"] = field(default_factory=list)


def parse(node: dict[str, Any] | None) -> Leaf | Group | None:
    if not node:
        return None
    op = str(node.get("op", "and")).lower()
    if op in LOGIC_OPS:
        children = [c for c in (parse(child) for child in node.get("children", [])) if c is not None]
        if not children:
            return None
        return Group(op=op, children=children)
    field_name = str(node.get("field", "")).lower()
    if field_name not in FIELD_COLUMNS:
        raise FilterError(f"不支持的字段: {field_name}")
    value_type = FIELD_COLUMNS[field_name][1]
    allowed = STRING_OPS if value_type == "string" else NUMBER_OPS
    if op not in allowed:
        raise FilterError(f"字段 {field_name} 不支持操作符 {op}")
    return Leaf(field=field_name, op=op, value=node.get("value"))


# 双语字段：这些字段中文名和英文名都该能筛中。
# 玩家从界面看到「战列舰」，但 API 脚本可能还在写 `Battleship`，两边都不能拒。
BILINGUAL: dict[str, tuple[ColumnElement, ColumnElement]] = {
    "name": (ItemType.name_zh, ItemType.name),
    "group": (ItemType.group_name_zh, ItemType.group_name),
    "tech": (ItemType.tech, ItemType.tech),  # 档次只有英文标识，展示层才译
    "location": (Location.name_zh, Location.name),
    "region": (Location.region_name_zh, Location.region_name),
    "system": (Location.system_name_zh, Location.system_name),
}


def _apply_op(column: ColumnElement, op: str, value) -> ColumnElement:
    if op == "eq":
        return column == value
    if op == "ne":
        return column != value
    if op == "contains":
        return column.like(f"%{value}%")
    if op == "starts_with":
        return column.like(f"{value}%")
    if op == "ends_with":
        return column.like(f"%{value}")
    if op == "gt":
        return column > value
    if op == "gte":
        return column >= value
    if op == "lt":
        return column < value
    if op == "lte":
        return column <= value
    if op == "in":
        values = value if isinstance(value, (list, tuple)) else [value]
        if not values:
            return false()
        return column.in_(values)
    if op == "between":
        low, high = value
        return column.between(low, high)
    raise FilterError(f"未实现的操作符: {op}")


def compile_filter(node: Leaf | Group | None) -> ColumnElement:
    if node is None:
        return true()
    if isinstance(node, Group):
        compiled = [compile_filter(child) for child in node.children]
        if node.op == "and":
            return and_(*compiled)
        if node.op == "or":
            return or_(*compiled)
        return ~and_(*compiled)

    column = FIELD_COLUMNS[node.field][0]
    op, value = node.op, node.value
    pair = BILINGUAL.get(node.field)
    if pair and op in ("contains", "starts_with", "ends_with", "eq"):
        zh, en = pair
        # 空的中文列不会误命中，所以直接 or 起来最省事
        return or_(_apply_op(zh, op, value), _apply_op(en, op, value))
    return _apply_op(column, op, value)


def quick_search(term: str) -> ColumnElement:
    """上游“全列搜索”的等价物：跨名称/类别/地点/所有者。

    物品名同时匹配中英文——玩家可能搜「伊什塔」也可能搜「Ishtar」。
    """
    pattern = f"%{term}%"
    return or_(
        ItemType.name.like(pattern),
        ItemType.name_zh.like(pattern),
        ItemType.category_name.like(pattern),
        ItemType.group_name.like(pattern),
        ItemType.group_name_zh.like(pattern),
        Location.name.like(pattern),
        Location.region_name.like(pattern),
        Character.name.like(pattern),
        Asset.tags.like(pattern),
    )