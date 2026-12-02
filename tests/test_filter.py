"""筛选器单测：白名单校验 + SQL 生成（不连库，只编译）。"""
from __future__ import annotations

import unittest

from sqlalchemy import select

from app.models import Asset, ItemType
from app.services import filter as flt


def compile_sql(node):
    stmt = select(Asset.item_id).select_from(Asset).join(ItemType, ItemType.type_id == Asset.type_id)
    stmt = stmt.where(flt.compile_filter(node))
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


class TestFilterParse(unittest.TestCase):
    def test_empty(self):
        self.assertIsNone(flt.parse(None))
        self.assertIsNone(flt.parse({"op": "and", "children": []}))

    def test_unknown_field_rejected(self):
        with self.assertRaises(flt.FilterError):
            flt.parse({"field": "delete_all", "op": "eq", "value": 1})

    def test_bad_operator_rejected(self):
        with self.assertRaises(flt.FilterError):
            flt.parse({"field": "quantity", "op": "contains", "value": 1})

    def test_string_op_on_number_rejected(self):
        with self.assertRaises(flt.FilterError):
            flt.parse({"field": "name", "op": "gt", "value": "x"})


class TestFilterCompile(unittest.TestCase):
    def test_leaf(self):
        node = flt.parse({"field": "category", "op": "eq", "value": "Ship"})
        sql = compile_sql(node)
        self.assertIn("item_types.category_name", sql)
        self.assertIn("Ship", sql)

    def test_and_in(self):
        node = flt.parse(
            {
                "op": "and",
                "children": [
                    {"field": "category", "op": "in", "value": ["Ship", "Module"]},
                    {"field": "quantity", "op": "gte", "value": 10},
                ],
            }
        )
        sql = compile_sql(node)
        self.assertIn("AND", sql)
        self.assertIn("IN", sql)
        self.assertIn(">=", sql)

    def test_or_contains(self):
        node = flt.parse(
            {
                "op": "or",
                "children": [
                    {"field": "name", "op": "contains", "value": "Rifter"},
                    {"field": "region", "op": "eq", "value": "The Forge"},
                ],
            }
        )
        sql = compile_sql(node)
        self.assertIn("OR", sql)
        self.assertIn("LIKE", sql)

    def test_between(self):
        node = flt.parse({"field": "security", "op": "between", "value": [0.5, 1.0]})
        sql = compile_sql(node)
        self.assertIn("BETWEEN", sql)

    def test_empty_in_gives_false(self):
        node = flt.parse({"field": "category", "op": "in", "value": []})
        sql = compile_sql(node)
        self.assertIn("false", sql.lower())

    def test_quick_search(self):
        stmt = select(Asset.item_id).where(flt.quick_search("Jita"))
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        self.assertIn("LIKE", sql)


if __name__ == "__main__":
    unittest.main()