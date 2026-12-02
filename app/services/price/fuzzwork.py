"""Fuzzwork 市场聚合。

接口：`GET https://market.fuzzwork.co.uk/aggregates/?region=<region_id>&types=<csv>`
一次最多几百个 type（URL 长度限制），返回结构：

    {"34": {"buy": {"weightedAverage": "...", "max": "...", "min": "...",
                    "median": "...", "percentile": "...", "volume": "...",
                    "orderCount": "...", "stddev": "..."},
            "sell": {...}},
     "35": {...}}

注意：所有数值都是**字符串**，且冷门物品可能返回空对象或 "0.00"。
解析时一律走 _num()/_int()，坏数据直接归零而不是抛异常。
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence

import httpx

from app.services.price.base import MODE_SOURCES, PriceSourceError, RegionQuote

log = logging.getLogger(__name__)

BASE_URL = "https://market.fuzzwork.co.uk/aggregates/"
USER_AGENT = "jeve-web/0.2 (+https://github.com/GoldenGnu/jeveassets fork)"
TIMEOUT = 25.0
RETRIES = 2

Progress = Callable[[str, str], None] | None


def _num(payload: dict, key: str) -> float:
    raw = payload.get(key)
    if raw is None:
        return 0.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 0.0
    if value != value or value in (float("inf"), float("-inf")):  # NaN / inf
        return 0.0
    return value


def _int(payload: dict, key: str) -> int:
    value = _num(payload, key)
    if value <= 0:
        return 0
    return int(value)


def parse_aggregates(payload: dict, region_id: int) -> list[RegionQuote]:
    """把 Fuzzwork 响应变成 RegionQuote 列表（纯函数，便于单测）。"""
    quotes: list[RegionQuote] = []
    if not isinstance(payload, dict):
        return quotes
    for raw_type_id, bucket in payload.items():
        try:
            type_id = int(raw_type_id)
        except (TypeError, ValueError):
            continue
        if not isinstance(bucket, dict):
            continue

        quote = RegionQuote(type_id=type_id, region_id=region_id)
        for mode, (side, field_name) in MODE_SOURCES.items():
            side_payload = bucket.get(side)
            if not isinstance(side_payload, dict):
                continue
            quote.prices[mode] = _num(side_payload, field_name)

        buy = bucket.get("buy") if isinstance(bucket.get("buy"), dict) else {}
        sell = bucket.get("sell") if isinstance(bucket.get("sell"), dict) else {}
        quote.sell_volume = _int(sell, "volume")
        quote.buy_volume = _int(buy, "volume")
        quote.sell_orders = _int(sell, "orderCount")
        quote.buy_orders = _int(buy, "orderCount")

        if quote.usable():
            quotes.append(quote)
    return quotes


class FuzzworkClient:
    """带重试的 aggregates 客户端。每次 refresh 复用一个实例，内部共用连接池。"""

    def __init__(self, client: httpx.Client | None = None, source_key: str = "fuzzwork") -> None:
        self._client = client or httpx.Client(
            timeout=TIMEOUT,
            headers={"Host": "market.fuzzwork.co.uk", "User-Agent": USER_AGENT},
        )
        self._owns = client is None
        self.source_key = source_key

    def close(self) -> None:
        if self._owns:
            self._client.close()

    def __enter__(self) -> "FuzzworkClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def fetch_chunk(self, region_id: int, type_ids: Sequence[int]) -> list[RegionQuote]:
        params = {"region": str(region_id), "types": ",".join(str(t) for t in type_ids)}
        last_error: Exception | None = None
        for attempt in range(RETRIES + 1):
            try:
                resp = self._client.get(BASE_URL, params=params)
                if resp.status_code == 200:
                    return parse_aggregates(resp.json(), region_id)
                if resp.status_code in (429, 503):
                    last_error = PriceSourceError(f"Fuzzwork 限流/不可用: HTTP {resp.status_code}")
                elif resp.status_code >= 500:
                    last_error = PriceSourceError(f"Fuzzwork 服务端错误: HTTP {resp.status_code}")
                else:
                    # 4xx 基本是参数问题，重试没意义
                    raise PriceSourceError(f"Fuzzwork 请求被拒: HTTP {resp.status_code}")
            except (httpx.HTTPError, ValueError) as exc:
                last_error = exc
            if attempt < RETRIES:
                continue
        raise PriceSourceError(f"Fuzzwork 拉取失败（{region_id}/{len(type_ids)} types）: {last_error}")

    def fetch(
        self,
        region_id: int,
        type_ids: Iterable[int],
        progress: Progress = None,
        chunk_size: int = 200,
    ) -> list[RegionQuote]:
        ids = [int(t) for t in type_ids]
        if not ids:
            return []
        quotes: list[RegionQuote] = []
        total = len(ids)
        failed_chunks = 0
        for start in range(0, total, chunk_size):
            chunk = ids[start : start + chunk_size]
            try:
                quotes.extend(self.fetch_chunk(region_id, chunk))
            except PriceSourceError as exc:
                # 单个分块失败不让整轮失败：区域优先链下一轮还有机会
                failed_chunks += 1
                log.warning("%s", exc)
                if progress:
                    progress("warn", f"价格分块失败 {start + 1}-{start + len(chunk)}：{exc}")
                continue
            if progress:
                progress(
                    "info",
                    f"价格 {region_id}：请求 {min(start + chunk_size, total)}/{total}，"
                    f"有报价 {len(quotes)} 个",
                )
        if failed_chunks and not quotes:
            raise PriceSourceError(f"Fuzzwork 全部 {failed_chunks} 个分块失败")
        return quotes