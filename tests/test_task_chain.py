"""授权后的补抓链：资产一入库就要按市场价重估。

价格是全局任务（`requires_character=False`），放在角色链里由作业执行器
在第一个角色上跑一次；1 小时内命中缓存会跳过，不会每次添加角色都打一遍 Fuzzwork。
"""
from __future__ import annotations

import unittest

from app.services.esi import tasks as task_defs


class TestCharacterChain(unittest.TestCase):
    def test_prices_runs_after_assets(self) -> None:
        chain = task_defs.CHARACTER_CHAIN
        self.assertIn("assets", chain)
        self.assertIn("prices", chain, "授权后要立刻按市场价重估，缺了 prices 会先用 SDE 底价顶着")
        self.assertGreater(
            chain.index("prices"),
            chain.index("assets"),
            "价格必须在资产入库之后跑，否则没有 type 需要定价",
        )

    def test_prices_is_global_task(self) -> None:
        self.assertIn("prices", task_defs.GLOBAL_TASKS)

    def test_prices_getter_does_not_require_character(self) -> None:
        from app.services.esi.getters.prices import PricesGetter

        getter = PricesGetter()
        self.assertFalse(getter.requires_character)

    def test_chain_has_no_duplicates(self) -> None:
        chain = task_defs.CHARACTER_CHAIN
        self.assertEqual(len(chain), len(set(chain)))

    def test_default_mode_is_market_based(self) -> None:
        """估值默认口径是「按量加权的卖价均值」，即市场价，不是 SDE 底价。"""
        from app.services import valuation

        self.assertEqual(valuation.DEFAULT_MODE, "sell_avg")
        self.assertIn("sell_avg", valuation.PRICE_MODES)


if __name__ == "__main__":
    unittest.main()
