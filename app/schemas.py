"""API 响应模型（pydantic）。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, TypeVar, Literal, Annotated

from pydantic import BaseModel, Field, field_validator

T = TypeVar("T")


class Meta(BaseModel):
    total: int = 0
    page: int = 1
    page_size: int = 50
    generated_at: datetime | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class Envelope(BaseModel, Generic[T]):
    data: T
    meta: Meta = Field(default_factory=Meta)


class CharacterOut(BaseModel):
    id: int
    character_id: int
    name: str
    corporation_name: str | None = None
    is_corp: bool = False
    scopes: list[str] = Field(default_factory=list)
    missing_scopes: list[str] = Field(default_factory=list)
    invalid: bool = False
    token_ok: bool = True
    asset_count: int = 0
    last_assets_update: datetime | None = None

    model_config = {"from_attributes": True}


class MeOut(BaseModel):
    user_id: int
    display_name: str
    mock_mode: bool
    esi_configured: bool
    # 账号标识（邮箱体系）。为空 = 老账号，可见性按设备过滤
    email: str | None = None
    scope_mode: str = "auto"
    characters: list[CharacterOut] = Field(default_factory=list)


class AssetRow(BaseModel):
    # 数据库主键：item_id 在不同角色间可能重复，写操作要用它
    asset_id: int = 0
    item_id: int
    type_id: int
    name: str
    # 英文原值用于筛选/二次查询
    category: str | None = None
    category_label: str = ""
    group: str | None = None
    group_label: str = ""
    tech: str | None = None
    tech_label: str = ""
    owner: str
    location: str
    region: str | None = None
    security: float | None = None
    security_label: str = ""
    location_flag: str | None = None
    flag_label: str = ""
    quantity: int
    volume: float
    volume_total: float
    unit_price: float
    value: float
    price_source: str = ""
    price_source_label: str = ""
    is_singleton: bool = False
    parent_id: int | None = None
    depth: int = 0
    # 折叠视图用：这一行（舰船/容器）里装了多少子项、合计多少
    children_count: int = 0
    children_value: float = 0.0
    tags: str | None = None


class ColumnDef(BaseModel):
    key: str
    label: str
    type: str = "string"
    width: int | None = None
    align: str = "left"
    sortable: bool = True
    # 渲染时改读哪个字段（品类/位置这类值列是英文，显示列是中文）
    display: str | None = None


class FacetOut(BaseModel):
    categories: list[dict[str, Any]]
    groups: list[dict[str, Any]]
    techs: list[dict[str, Any]] = []
    locations: list[dict[str, Any]]
    owners: list[dict[str, Any]]


class SummaryRow(BaseModel):
    key: str
    label: str
    items: int
    quantity: int
    value: float
    share: float = 0.0


def normalize_tags(value: str | None) -> str | None:
    parts = list(dict.fromkeys(t.strip() for t in (value or "").replace("，", ",").split(",") if t.strip()))
    if len(parts) > 20 or any(len(t) > 32 for t in parts):
        raise ValueError("最多 20 个标签，单个标签最长 32 字")
    return ",".join(parts) or None


class AssetPatch(BaseModel):
    model_config = {"extra": "forbid"}
    tags: str | None = Field(default=None, max_length=2000)
    name_custom: str | None = Field(default=None, max_length=120)

    @field_validator("tags")
    @classmethod
    def valid_tags(cls, value):
        return normalize_tags(value)


class BulkTags(BaseModel):
    model_config = {"extra": "forbid"}
    asset_ids: list[Annotated[int, Field(strict=True, gt=0)]] = Field(min_length=1, max_length=500)
    tags: str = Field(min_length=1, max_length=2000)
    mode: Literal["add", "replace"] = "add"

    @field_validator("tags")
    @classmethod
    def valid_tags(cls, value):
        normalized = normalize_tags(value)
        if not normalized:
            raise ValueError("tags 不能为空")
        return normalized


class UpdateRequest(BaseModel):
    character_id: int | None = None
    # 不传 = 用后端 DEFAULT_CHAIN（含钱包/合同/快照）。
    # 以前默认 ["assets"]，前端不传 tasks 就只抓资产，钱包合同永远不更新。
    tasks: list[str] = Field(default_factory=list)
    force: bool = False


class JobOut(BaseModel):
    id: str
    status: str
    tasks: list[str] = Field(default_factory=list)
    explicit_character_ids: list[int] = Field(default_factory=list, alias="character_ids")
    log: list[dict[str, Any]] = Field(default_factory=list)
    origin: str = "manual"
    created_at: datetime | None = None
    finished_at: datetime | None = None

    model_config = {"populate_by_name": True}


class PriceStatusOut(BaseModel):
    rows: int = 0
    sources: list[dict[str, Any]] = Field(default_factory=list)
    newest_at: datetime | None = None
    oldest_at: datetime | None = None
    age_seconds: int | None = None
    stale: bool = False


class SchedulerStatusOut(BaseModel):
    enabled: bool
    interval: int
    ticks: int
    last_tick: str | None = None
    last_started: list[str] = Field(default_factory=list)
    auto_tasks: list[str] = Field(default_factory=list)
    character_chain: list[str] = Field(default_factory=list)
    budget: dict[str, Any] = Field(default_factory=dict)