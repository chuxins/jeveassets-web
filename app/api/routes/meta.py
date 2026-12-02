"""元数据：表格列定义（对应上游 EnumTableColumn）、筛选项、价格模式、汇总维度。

前端表头完全由这里驱动，换列不用改前端代码。
P1a 起列定义区分「值列」和「显示列」：`key` 决定排序/筛选用的字段，
`display` 决定渲染用的字段——品类、位置这类需要中文的地方两者不同。
"""
from __future__ import annotations

from fastapi import APIRouter

from app.schemas import ColumnDef
from app.services import valuation
from app.services.filter import FIELD_COLUMNS
from app.services.i18n import DIMENSION_ZH, PRICE_MODE_ZH
from app.services.price.base import REGION_NAMES, SOURCES

router = APIRouter(prefix="/api", tags=["meta"])

ASSET_COLUMNS: list[ColumnDef] = [
    ColumnDef(key="name", label="名称", type="string", width=280),
    ColumnDef(
        key="category", label="品类", type="string", width=110, display="category_label"
    ),
    ColumnDef(key="group", label="组", type="string", width=170, display="group_label"),
    ColumnDef(key="tech", label="档次", type="string", width=90, display="tech_label"),
    ColumnDef(key="owner", label="角色", type="string", width=150),
    ColumnDef(key="location", label="地点", type="string", width=260),
    ColumnDef(key="region", label="星域", type="string", width=130),
    ColumnDef(
        key="security", label="安等", type="number", width=80, align="right", display="security_label"
    ),
    ColumnDef(
        key="flag", label="位置", type="string", width=120, display="flag_label"
    ),
    ColumnDef(key="quantity", label="数量", type="number", width=90, align="right"),
    ColumnDef(key="volume_total", label="体积 m³", type="number", width=110, align="right"),
    ColumnDef(key="unit_price", label="单价 ISK", type="number", width=150, align="right"),
    ColumnDef(key="value", label="总值 ISK", type="number", width=170, align="right"),
    ColumnDef(
        key="price_source",
        label="价格来源",
        type="string",
        width=100,
        sortable=False,
        display="price_source_label",
    ),
    ColumnDef(key="depth", label="层级", type="number", width=70, align="right"),
    # 标签是本地数据（不打 ESI 同步），所以不可排序，但可以按它筛选
    ColumnDef(key="tags", label="标签", type="string", width=150, sortable=False),
]

FIELD_ZH: dict[str, str] = {
    "name": "名称",
    "category": "品类",
    "group": "组",
    "owner": "角色",
    "location": "地点",
    "region": "星域",
    "system": "星系",
    "security": "安等",
    "quantity": "数量",
    "type_id": "类型 ID",
    "item_id": "物品 ID",
    "flag": "位置",
    "tags": "标签",
    "custom_name": "自定义名",
}

OPERATOR_ZH: dict[str, str] = {
    "eq": "等于",
    "ne": "不等于",
    "contains": "包含",
    "starts_with": "开头是",
    "ends_with": "结尾是",
    "in": "属于",
    "gt": "大于",
    "gte": "大于等于",
    "lt": "小于",
    "lte": "小于等于",
    "between": "区间",
    "and": "并且",
    "or": "或者",
    "not": "非",
}


@router.get("/schema/columns/assets", response_model=list[ColumnDef])
def asset_columns() -> list[ColumnDef]:
    return ASSET_COLUMNS


@router.get("/schema/filters/assets")
def filter_schema() -> dict:
    return {
        "data": {
            "fields": [
                {"key": key, "label": FIELD_ZH.get(key, key), "type": value_type}
                for key, (_, value_type) in FIELD_COLUMNS.items()
            ],
            "operations": {
                "string": ["eq", "ne", "contains", "starts_with", "ends_with", "in"],
                "number": ["eq", "ne", "gt", "gte", "lt", "lte", "between", "in"],
            },
            "operations_zh": OPERATOR_ZH,
            "logic": ["and", "or", "not"],
        }
    }


@router.get("/meta/price-modes")
def price_modes() -> dict:
    return {
        "data": [{"key": mode, "label": PRICE_MODE_ZH.get(mode, mode)} for mode in valuation.PRICE_MODES],
        "default": valuation.DEFAULT_MODE,
    }


@router.get("/meta/dimensions")
def dimensions() -> dict:
    return {
        "data": [{"key": key, "label": label} for key, label in DIMENSION_ZH.items()]
    }


@router.get("/meta/price-sources")
def price_sources() -> dict:
    return {
        "data": [
            {"key": s.key, "label": s.label, "ttl": s.default_ttl, "needs_key": s.needs_key}
            for s in SOURCES.values()
        ],
        "regions": [{"id": rid, "name": name} for rid, name in REGION_NAMES.items()],
    }