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
