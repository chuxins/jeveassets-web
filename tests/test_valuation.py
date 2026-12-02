"""估值逻辑单测：对应上游 MyAsset 的价格/体积/复现计算。"""
from __future__ import annotations

import unittest

from app.services import valuation


class TestResolveUnitPrice(unittest.TestCase):
    def test_custom_wins(self):
        price, source = valuation.resolve_unit_price(
            custom_price=100.0, market_price=50.0, sde_price=10.0
        )
        self.assertEqual((price, source), (100.0, "custom"))

    def test_falls_back_to_market(self):
        price, source = valuation.resolve_unit_price(
            custom_price=None, market_price=50.0, sde_price=10.0
        )
        self.assertEqual((price, source), (50.0, "market"))

    def test_falls_back_to_sde(self):
        price, source = valuation.resolve_unit_price(
            custom_price=0, market_price=None, sde_price=10.0
        )
        self.assertEqual((price, source), (10.0, "sde"))

    def test_zero_when_nothing(self):
        self.assertEqual(valuation.resolve_unit_price(custom_price=None, market_price=0, sde_price=None),
                         (0.0, "none"))


class TestValueMath(unittest.TestCase):
    def test_asset_value(self):
        self.assertAlmostEqual(valuation.asset_value(120, 4.5), 540.0)

    def test_volume_total(self):
        self.assertAlmostEqual(valuation.total_volume(10, 2.5), 25.0)

    def test_value_per_volume_zero_guard(self):
        self.assertEqual(valuation.value_per_volume(1000.0, 0.0), 0.0)

    def test_value_per_volume(self):
        self.assertAlmostEqual(valuation.value_per_volume(1000.0, 25.0), 40.0)

    def test_share(self):
        self.assertAlmostEqual(valuation.share(25, 100), 0.25)
        self.assertEqual(valuation.share(25, 0), 0.0)


class TestReprocessed(unittest.TestCase):
    def test_reprocessed_value(self):
        # 40 单位 Tritanium + 20 Pyerite，批量 100，产出率 0.906
        materials = [(34, 400.0), (35, 200.0)]
        prices = {34: 4.0, 35: 8.0}
        value = valuation.reprocessed_value(materials, portion_size=100, material_prices=prices)
        expected = ((400 / 100) * 4.0 + (200 / 100) * 8.0) * 0.906
        self.assertAlmostEqual(value, expected)

    def test_unknown_material_ignored(self):
        value = valuation.reprocessed_value([(999, 10.0)], 1, {})
        self.assertEqual(value, 0.0)

    def test_delta(self):
        delta, percent = valuation.reprocessed_delta(100.0, 130.0)
        self.assertAlmostEqual(delta, 30.0)
        self.assertAlmostEqual(percent, 0.3)


if __name__ == "__main__":
    unittest.main()