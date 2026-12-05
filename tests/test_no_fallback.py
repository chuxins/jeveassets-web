"""蓝图 / 深渊 / 杂项：没有市价就不估，不拿 SDE 底价兜底。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401  注册所有表
from app.db import Base
from app.models import Asset, ItemType, Price
from app.services import assets_query, valuation


def make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


def add_item(db, type_id, *, category, name, base_price, tech=None, quantity=1,
             market_price=None, market_source="fuzzwork", sde_price=None):
    db.add(ItemType(type_id=type_id, name=name, category_name=category,
                    base_price=base_price, tech=tech, volume=1.0))
    db.add(Asset(character_id=1, item_id=900000 + type_id, type_id=type_id,
                 location_id=60003760, root_location_id=60003760, quantity=quantity, depth=0))
    if market_price is not None:
        db.add(Price(type_id=type_id, source=market_source, location_type="region",
                     location_id=10000002, mode="sell_avg", price=market_price))
    if sde_price is not None:
        db.add(Price(type_id=type_id, source="sde", location_type="region",
                     location_id=0, mode="sell_avg", price=sde_price))
    db.commit()


def value_of(db, type_id):
    return float(db.scalar(
        select(assets_query.value_expr("sell_avg"))
        .select_from(Asset)
        .join(ItemType, ItemType.type_id == Asset.type_id)
        .where(Asset.type_id == type_id)
    ) or 0.0)


def source_of(db, type_id):
    return db.scalar(
        select(assets_query.price_source_scalar("sell_avg"))
        .select_from(Asset)
        .join(ItemType, ItemType.type_id == Asset.type_id)
        .where(Asset.type_id == type_id)
    )


class TestNoFallbackRule(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()

    def tearDown(self) -> None:
        self.db.close()

    def test_blueprint_without_market_is_zero(self) -> None:
        add_item(self.db, 12817, category="Blueprint", name="爆燃 L 蓝图",
                 base_price=10_000_000_000, sde_price=10_000_000_000, quantity=94)
        self.assertEqual(value_of(self.db, 12817), 0.0)
        self.assertEqual(source_of(self.db, 12817), valuation.NO_MARKET_SOURCE)

    def test_blueprint_with_market_uses_market(self) -> None:
        add_item(self.db, 12818, category="Blueprint", name="某蓝图",
                 base_price=10_000_000_000, sde_price=10_000_000_000,
                 market_price=5_000_000, quantity=2)
        self.assertAlmostEqual(value_of(self.db, 12818), 10_000_000.0)
        self.assertEqual(source_of(self.db, 12818), "fuzzwork")

    def test_abyssal_tech_is_zero_without_market(self) -> None:
        add_item(self.db, 47832, category="Module", tech="Abyssal",
                 name="重型深渊能量中和器", base_price=3_000_000_000, quantity=8)
        self.assertEqual(value_of(self.db, 47832), 0.0)
        self.assertEqual(source_of(self.db, 47832), valuation.NO_MARKET_SOURCE)

    def test_misc_category_is_zero_without_market(self) -> None:
        add_item(self.db, 29148, category="SKINs", name="某涂装", base_price=500_000_000)
        self.assertEqual(value_of(self.db, 29148), 0.0)
        self.assertEqual(source_of(self.db, 29148), valuation.NO_MARKET_SOURCE)

    def test_normal_module_still_falls_back_to_sde(self) -> None:
        """普通装备不受影响：没市价仍然用 SDE 底价兜底。"""
        add_item(self.db, 1234, category="Module", name="普通装备",
                 base_price=1_000_000, sde_price=1_000_000, quantity=3)
        self.assertAlmostEqual(value_of(self.db, 1234), 3_000_000.0)
        self.assertEqual(source_of(self.db, 1234), "sde")

    def test_normal_item_base_price_fallback_unchanged(self) -> None:
        add_item(self.db, 5678, category="Material", name="三钛合金", base_price=4.0, quantity=100)
        self.assertAlmostEqual(value_of(self.db, 5678), 400.0)

    def test_category_list_is_configurable(self) -> None:
        add_item(self.db, 777, category="Module", name="会被配置关掉的装备", base_price=1_000.0)
        self.assertAlmostEqual(value_of(self.db, 777), 1_000.0)
        with patch.object(assets_query.valuation._settings, "no_fallback_categories",
                          "Module", create=False):
            self.assertEqual(value_of(self.db, 777), 0.0)


class TestSellBuyFallback(unittest.TestCase):
    """只有买单、没有卖单时，先退同档买价，再退 SDE 底价。

    实例：克里石（4级）Jita 只有买单 201 ISK，底价却是 399,926，
    直接跌到 SDE 会把 3265 单位估成 13 亿（实际约 65 万）。
    """

    def setUp(self) -> None:
        self.db = make_db()

    def tearDown(self) -> None:
        self.db.close()

    def _add_with_buy_only(self, type_id: int = 81903, buy: float = 201.07,
                           base: float = 399_926.0, category: str = "Asteroid",
                           quantity: int = 3265):
        self.db.add(ItemType(type_id=type_id, name="Kylixium IV-Grade", name_zh="克里石（4级）",
                             category_name=category, base_price=base, volume=0.1))
        self.db.add(Asset(character_id=1, item_id=900000 + type_id, type_id=type_id,
                          location_id=60003760, root_location_id=60003760,
                          quantity=quantity, depth=0))
        self.db.add(Price(type_id=type_id, source="fuzzwork", location_type="region",
                          location_id=10000002, mode="buy_avg", price=buy,
                          buy_volume=637552, buy_orders=3))
        self.db.commit()

    def test_sell_missing_falls_back_to_buy(self) -> None:
        self._add_with_buy_only()
        # 3265 × 201.07 ≈ 656,494，而不是 3265 × 399,926 ≈ 13 亿
        self.assertAlmostEqual(value_of(self.db, 81903), 3265 * 201.07, places=1)
        self.assertEqual(source_of(self.db, 81903), "fuzzwork")

    def test_sell_present_wins_over_buy(self) -> None:
        self._add_with_buy_only(type_id=900001, buy=201.07, base=399_926.0, quantity=10)
        self.db.add(Price(type_id=900001, source="fuzzwork", location_type="region",
                          location_id=10000002, mode="sell_avg", price=250.0,
                          sell_volume=100, sell_orders=2))
        self.db.commit()
        self.assertAlmostEqual(value_of(self.db, 900001), 10 * 250.0)

    def test_no_sell_no_buy_still_uses_base_price(self) -> None:
        self.db.add(ItemType(type_id=900002, name="普通矿石", category_name="Asteroid", base_price=50.0))
        self.db.add(Asset(character_id=1, item_id=990002, type_id=900002,
                          location_id=60003760, root_location_id=60003760, quantity=4, depth=0))
        self.db.commit()
        self.assertAlmostEqual(value_of(self.db, 900002), 200.0)

    def test_no_sell_no_buy_blueprint_stays_no_market(self) -> None:
        self.db.add(ItemType(type_id=900003, name="某蓝图", category_name="Blueprint",
                             base_price=10_000_000_000))
        self.db.add(Asset(character_id=1, item_id=990003, type_id=900003,
                          location_id=60003760, root_location_id=60003760, quantity=1, depth=0))
        self.db.commit()
        self.assertEqual(value_of(self.db, 900003), 0.0)
        self.assertEqual(source_of(self.db, 900003), valuation.NO_MARKET_SOURCE)

    def test_blueprint_with_buy_only_uses_buy(self) -> None:
        self._add_with_buy_only(type_id=900004, category="Blueprint", buy=5_000.0,
                                base=10_000_000_000, quantity=2)
        self.assertAlmostEqual(value_of(self.db, 900004), 10_000.0)

    def test_sde_sell_row_does_not_block_buy_fallback(self) -> None:
        """真实案例：prices 表里有 sde 的 sell_avg 行（399,926），真实买价只有 201。

        如果只判断「有没有 sell_avg」，这条 sde 行会让买价永远轮不到，
        克里石就一直被估成 13 亿。
        """
        self._add_with_buy_only()  # 克里石：buy_avg 201.07，无卖单
        self.db.add(Price(type_id=81903, source="sde", location_type="region",
                          location_id=0, mode="sell_avg", price=399_926.0))
        self.db.commit()
        self.assertAlmostEqual(value_of(self.db, 81903), 3265 * 201.07, places=1)
        self.assertEqual(source_of(self.db, 81903), "fuzzwork")

    def test_sde_sell_row_still_used_when_no_buy(self) -> None:
        """连买价都没有时，仍然退回 sde 卖价行 / 底价，行为不变。"""
        self.db.add(ItemType(type_id=900010, name="冷门杂货", category_name="Asteroid", base_price=9.0))
        self.db.add(Asset(character_id=1, item_id=990010, type_id=900010,
                          location_id=60003760, root_location_id=60003760, quantity=3, depth=0))
        self.db.add(Price(type_id=900010, source="sde", location_type="region",
                          location_id=0, mode="sell_avg", price=12.0))
        self.db.commit()
        self.assertAlmostEqual(value_of(self.db, 900010), 36.0)
        self.assertEqual(source_of(self.db, 900010), "sde")

    def test_expensive_ship_keeps_base_price_instead_of_low_buy(self) -> None:
        """舰船不走买价回退：冥府级买价只有 9.2 亿，底价 200 亿，用买价会严重低估。"""
        self.db.add(ItemType(type_id=22852, name="Nyx", name_zh="万古级",
                             category_name="Ship", base_price=20_000_000_000))
        self.db.add(Asset(character_id=1, item_id=992852, type_id=22852,
                          location_id=60003760, root_location_id=60003760, quantity=1, depth=0))
        self.db.add(Price(type_id=22852, source="fuzzwork", location_type="region",
                          location_id=10000002, mode="buy_avg", price=925_206_666.67))
        self.db.commit()
        # 走 SDE 底价，而不是 9.25 亿的低买价
        self.assertAlmostEqual(value_of(self.db, 22852), 20_000_000_000.0)

    def test_buy_fallback_list_is_configurable(self) -> None:
        self._add_with_buy_only(type_id=81904, quantity=10)
        with patch.object(assets_query.valuation._settings, "buy_fallback_categories",
                          "Ship", create=False):
            # 品类不在名单里 → 回到 SDE 底价
            self.assertAlmostEqual(value_of(self.db, 81904), 10 * 399_926.0)

    def test_mode_mapping_covers_all_sell_modes(self) -> None:
        for sell, buy in (("sell_max", "buy_max"), ("sell_avg", "buy_avg"),
                          ("sell_median", "buy_median"), ("sell_pct", "buy_pct")):
            self.assertEqual(assets_query.SELL_TO_BUY_MODE[sell], buy)


class TestResolveUnitPrice(unittest.TestCase):
    def test_blueprint_skips_sde(self) -> None:
        price, source = valuation.resolve_unit_price(
            custom_price=None, market_price=None, sde_price=10_000_000_000,
            category="Blueprint",
        )
        self.assertEqual(price, 0.0)
        self.assertEqual(source, valuation.NO_MARKET_SOURCE)

    def test_blueprint_with_market(self) -> None:
        price, source = valuation.resolve_unit_price(
            custom_price=None, market_price=1e6, sde_price=1e10, category="Blueprint",
        )
        self.assertEqual(price, 1e6)
        self.assertEqual(source, "market")

    def test_blueprint_custom_price_wins(self) -> None:
        price, source = valuation.resolve_unit_price(
            custom_price=42.0, market_price=None, sde_price=1e10, category="Blueprint",
        )
        self.assertEqual(price, 42.0)
        self.assertEqual(source, "custom")

    def test_abyssal_tech(self) -> None:
        price, source = valuation.resolve_unit_price(
            custom_price=None, market_price=None, sde_price=3e9,
            category="Module", tech="Abyssal",
        )
        self.assertEqual(price, 0.0)
        self.assertEqual(source, valuation.NO_MARKET_SOURCE)

    def test_normal_item_keeps_sde(self) -> None:
        price, source = valuation.resolve_unit_price(
            custom_price=None, market_price=None, sde_price=123.0, category="Module",
        )
        self.assertEqual(price, 123.0)
        self.assertEqual(source, "sde")


if __name__ == "__main__":
    unittest.main()
