"""价格来源抽象。

上游 `io/price/` 的做法是「一个 fetcher 接口 + 多种实现 + 一个聚合器挑最优」。
这里保持同样的分层，但把 9 个价格模式一次性填满——Fuzzwork 的 aggregates 接口
一次请求就返回 buy/sell × max/avg/median/percentile，正好对上。

约定：
- 所有 fetcher 只负责「拿到某个 region 下若干 type 的原始报价」，不写库；
- 写库、区域优先链、过期清理归 `refresh.py`；
- 存储只保留聚合价，不存原始订单（否则表规模爆炸）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

# 价格模式 → (买卖方向, 聚合字段)
MODE_SOURCES: dict[str, tuple[str, str]] = {
    "sell_max": ("sell", "max"),
    "sell_avg": ("sell", "weightedAverage"),
    "sell_median": ("sell", "median"),
    "sell_pct": ("sell", "percentile"),
    "buy_max": ("buy", "max"),
    "buy_avg": ("buy", "weightedAverage"),
    "buy_median": ("buy", "median"),
    "buy_pct": ("buy", "percentile"),
}

# 除了 custom（用户手填，不由外部覆盖）
FETCHABLE_MODES: tuple[str, ...] = tuple(MODE_SOURCES)

SECONDS_PER_HOUR = 3600.0


@dataclass(slots=True)
class RegionQuote:
    """一个物品在一个区域的完整报价。"""

    type_id: int
    region_id: int
    prices: dict[str, float] = field(default_factory=dict)
    sell_volume: int = 0
    buy_volume: int = 0
    sell_orders: int = 0
    buy_orders: int = 0

    def usable(self) -> bool:
        """没有任何非零价格视为无效报价（下架/冷门物品）。"""
        return any(v > 0 for v in self.prices.values())


class PriceSourceError(RuntimeError):
    """价格源不可用。上层按「保留旧价 + 标记 stale」处理，不抛给用户。"""


@dataclass(frozen=True, slots=True)
class PriceSource:
    """价格源声明。source_key 会原样写进 prices.source，便于多源并存与对账。"""

    key: str
    label: str
    default_ttl: int
    # 单次请求最多带多少个 type（受 URL 长度限制）
    chunk_size: int = 200
    # 是否需要 API key（Janice 之类）
    needs_key: bool = False
    # 是否为权威兜底源（同一区域多源时优先级更高）
    priority: int = 100


FUZZWORK = PriceSource(
    key="fuzzwork",
    label="Fuzzwork 市场聚合",
    default_ttl=3600,
    chunk_size=200,
    priority=10,
)
JANICE = PriceSource(
    key="janice",
    label="Janice 估价",
    default_ttl=1800,
    chunk_size=100,
    needs_key=True,
    priority=5,
)
SDE = PriceSource(
    key="sde",
    label="SDE 基础价（兜底）",
    default_ttl=86400,
    chunk_size=1000,
    priority=900,
)

SOURCES: dict[str, PriceSource] = {s.key: s for s in (FUZZWORK, JANICE, SDE)}

# 区域优先链：先从主市场拿，拿不到再降级。上游可配置，这里给默认。
DEFAULT_REGIONS: tuple[int, ...] = (
    10000002,  # The Forge（Jita）
    10000043,  # Domain（Amarr）
    10000032,  # Sinq Laison（Dodixie）
    10000030,  # Heimatar（Rens）
    10000042,  # Metropolis（Hek）
)

REGION_NAMES: dict[int, str] = {
    10000002: "The Forge",
    10000043: "Domain",
    10000032: "Sinq Laison",
    10000030: "Heimatar",
    10000042: "Metropolis",
}