"""P1a 单测：Fuzzwork 解析、价格模式映射、中文标签、错误预算。"""
from __future__ import annotations

import unittest
from datetime import timedelta

from app.db import utcnow
from app.services.esi.budget import ErrorBudget
from app.services.i18n import zh_category, zh_flag, zh_price_mode, zh_scope, zh_security
from app.services.price.base import MODE_SOURCES, RegionQuote
from app.services.price.fuzzwork import parse_aggregates

# 真实响应片段（2024 版 Fuzzwork aggregates，字段全是字符串）
SAMPLE = {
    "34": {
        "buy": {
            "weightedAverage": "3.4241",
            "max": "4.09",
            "min": "0.01",
            "stddev": "1.07",
            "median": "3.4",
            "volume": "14372704590.0",
            "orderCount": "59",
            "percentile": "3.8141",
        },
        "sell": {
            "weightedAverage": "4.2",
            "max": "300100000.0",
            "min": "3.9",
            "stddev": "1.2",
            "median": "5.0",
            "volume": "6308898297.0",
            "orderCount": "69",
            "percentile": "4.018695103290235",
        },
    },
    # 冷门物品：市场上一张单都没有
    "44992": {"buy": {}, "sell": {}},
    # 坏数据：非法字符串必须归零而不是抛
    "99999": {"buy": {"weightedAverage": "n/a", "max": None}, "sell": {"median": ""}},
}


class TestParseAggregates(unittest.TestCase):
    def setUp(self) -> None:
        self.quotes = {q.type_id: q for q in parse_aggregates(SAMPLE, 10000002)}

    def test_all_modes_filled_from_one_call(self) -> None:
        q = self.quotes[34]
        self.assertEqual(set(q.prices), set(MODE_SOURCES))
        for mode in q.prices:
            self.assertGreater(q.prices[mode], 0, msg=mode)

    def test_mode_mapping_is_exact(self) -> None:
        q = self.quotes[34]
        self.assertAlmostEqual(q.prices["sell_avg"], 4.2)
        self.assertAlmostEqual(q.prices["sell_max"], 300100000.0)
        self.assertAlmostEqual(q.prices["sell_median"], 5.0)
        self.assertAlmostEqual(q.prices["sell_pct"], 4.018695103290235)
        self.assertAlmostEqual(q.prices["buy_avg"], 3.4241)
        self.assertAlmostEqual(q.prices["buy_max"], 4.09)

    def test_volume_and_orders(self) -> None:
        q = self.quotes[34]
        self.assertEqual(q.sell_volume, 6308898297)
        self.assertEqual(q.sell_orders, 69)
        self.assertEqual(q.buy_orders, 59)

    def test_empty_bucket_dropped(self) -> None:
        self.assertNotIn(44992, self.quotes)

    def test_garbage_values_drop_the_quote(self) -> None:
        # 非法字符串一律归零；全零的报价视为「没有报价」，不进库
        garbage = parse_aggregates({"99999": {"buy": {"weightedAverage": "n/a", "max": None}, "sell": {"median": ""}}}, 10000002)
        self.assertEqual(garbage, [])
        # 部分有效时保留有效的那些 mode
        partial = parse_aggregates({"99999": {"buy": {"weightedAverage": "x"}, "sell": {"median": "12.5"}}}, 10000002)
        self.assertEqual(len(partial), 1)
        self.assertAlmostEqual(partial[0].prices["sell_median"], 12.5)
        self.assertEqual(partial[0].prices.get("buy_avg", 0.0), 0.0)

    def test_non_dict_payload(self) -> None:
        self.assertEqual(parse_aggregates([], 10000002), [])
        self.assertEqual(parse_aggregates("nope", 10000002), [])


class TestRegionQuote(unittest.TestCase):
    def test_usable_needs_any_positive_price(self) -> None:
        q = RegionQuote(type_id=1, region_id=2)
        self.assertFalse(q.usable())
        q.prices["sell_avg"] = 0.0
        self.assertFalse(q.usable())
        q.prices["buy_avg"] = 1.5
        self.assertTrue(q.usable())


class TestI18n(unittest.TestCase):
    def test_category(self) -> None:
        self.assertEqual(zh_category("Ship"), "舰船")
        self.assertEqual(zh_category("Module"), "装备")
        self.assertEqual(zh_category(None), "未分类")
        self.assertEqual(zh_category("Weird New Thing"), "Weird New Thing")

    def test_flag(self) -> None:
        self.assertEqual(zh_flag("Hangar"), "机库")
        self.assertEqual(zh_flag("HiSlot0"), "高槽 1")
        self.assertEqual(zh_flag("CorpSAG2"), "公司部门 2")
        self.assertEqual(zh_flag(None), "")

    def test_price_mode(self) -> None:
        self.assertEqual(zh_price_mode("sell_avg"), "卖价加权均值")
        self.assertEqual(zh_price_mode("buy_max"), "买价最高")

    def test_security(self) -> None:
        self.assertEqual(zh_security(None), "未知")
        self.assertEqual(zh_security(0.9), "高安")
        self.assertEqual(zh_security(0.5), "高安")
        self.assertEqual(zh_security(0.4), "低安")
        self.assertEqual(zh_security(0.0), "零安")
        self.assertEqual(zh_security(-0.2), "零安")

    def test_scope(self) -> None:
        self.assertIn("资产", zh_scope("esi-assets.read_assets.v1"))


class TestErrorBudget(unittest.TestCase):
    def test_note_then_wait_is_non_blocking_when_healthy(self) -> None:
        budget = ErrorBudget()
        budget.note(90, utcnow() + timedelta(seconds=60))
        self.assertLess(budget.snapshot()["cooldown_seconds"], 1.0)
        with budget.slot():
            pass
        self.assertEqual(budget.snapshot()["remain"], 90)

    def test_low_remain_sets_cooldown(self) -> None:
        budget = ErrorBudget()
        budget.note(5, utcnow() + timedelta(seconds=30))
        snap = budget.snapshot()
        self.assertGreater(snap["cooldown_seconds"], 20)
        self.assertEqual(snap["remain"], 5)


if __name__ == "__main__":
    unittest.main()