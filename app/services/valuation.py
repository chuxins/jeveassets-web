"""估值引擎：纯函数 + 价格回退链（对应设计文档 §8.1）。"""
from __future__ import annotations

from dataclasses import dataclass

DEFAULT_MODE = "sell_avg"
PRICE_MODES = (
    "sell_max",
    "sell_avg",
    "sell_median",
    "sell_pct",
    "buy_max",
    "buy_avg",
    "buy_median",
    "buy_pct",
    "custom",
)
# 复现产出率（上游默认精炼效率 90.6%）
DEFAULT_REFINE_YIELD = 0.906
EPSILON = 1e-9


@dataclass(frozen=True)
class PriceQuote:
    type_id: int
    unit_price: float
    source: str


def resolve_unit_price(
    *,
    custom_price: float | None,
    market_price: float | None,
    sde_price: float | None,
) -> tuple[float, str]:
    """价格回退链：用户自定义价 → 市场价（Fuzzwork/Janice）→ SDE 兜底价 → 0。

    上游 `PriceDataSettings.getDefaultPrice` 也是这个优先级；
    Web 版把它显式化，便于前端展示“这个价格从哪来”。
    """
    if custom_price and custom_price > 0:
        return float(custom_price), "custom"
    if market_price and market_price > 0:
        return float(market_price), "market"
    if sde_price and sde_price > 0:
        return float(sde_price), "sde"
    return 0.0, "none"


def asset_value(quantity: int | float, unit_price: float) -> float:
    return float(quantity) * float(unit_price)


def total_volume(quantity: int | float, unit_volume: float | None) -> float:
    return float(quantity) * float(unit_volume or 0.0)


def value_per_volume(value: float, volume_total: float) -> float:
    """上游 MyAsset.getValuePerVolume()：ISK/m³，体积为 0 时返回 0 而不是除零。"""
    if volume_total <= EPSILON:
        return 0.0
    return float(value) / float(volume_total)


def reprocessed_value(
    materials: list[tuple[int, float]],
    portion_size: int,
    material_prices: dict[int, float],
    yield_rate: float = DEFAULT_REFINE_YIELD,
) -> float:
    """复现价值：Σ(材料数量 × 产出率 × 材料价)，按批量(portion_size)归一。

    对应上游 MyAsset.getPriceReprocessed() / ReprocessedMaterial。
    """
    if not materials or portion_size <= 0:
        return 0.0
    per_unit = 0.0
    for type_id, quantity in materials:
        price = material_prices.get(type_id, 0.0)
        if price <= 0:
            continue
        per_unit += (quantity / portion_size) * price
    return per_unit * yield_rate


def reprocessed_delta(value: float, reprocessed: float) -> tuple[float, float]:
    """复现差额与百分比（上游 getPriceReprocessedDifference / Percent）。"""
    delta = reprocessed - value
    percent = 0.0 if abs(value) <= EPSILON else delta / value
    return delta, percent


def share(value: float, total: float) -> float:
    if total <= EPSILON:
        return 0.0
    return float(value) / float(total)