"""资产扁平化单测：ESI 嵌套资产树 → 行（root_id / depth / parent_id）。"""
from __future__ import annotations

import unittest

from app.services.esi.getters.assets import flatten_assets


class TestFlattenAssets(unittest.TestCase):
    def test_flat_list(self):
        payload = [
            {"item_id": 1, "type_id": 34, "location_id": 60003760, "quantity": 100},
            {"item_id": 2, "type_id": 35, "location_id": 60003760, "quantity": 50},
        ]
        rows = flatten_assets(payload)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["depth"] for r in rows}, {0})
        self.assertEqual(rows[0]["root_id"], 1)
        self.assertIsNone(rows[0]["parent_id"])

    def test_nested_container(self):
        payload = [
            {
                "item_id": 10,
                "type_id": 587,
                "location_id": 60003760,
                "quantity": 1,
                "is_singleton": True,
                "items": [
                    {"item_id": 11, "type_id": 3634, "location_id": 60003760, "quantity": 1},
                    {"item_id": 12, "type_id": 34, "location_id": 60003760, "quantity": 500,
                     "items": [
                         {"item_id": 13, "type_id": 35, "location_id": 60003760, "quantity": 200},
                     ]},
                ],
            }
        ]
        rows = {r["item_id"]: r for r in flatten_assets(payload)}
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[10]["root_id"], 10)
        self.assertEqual(rows[11]["parent_id"], 10)
        self.assertEqual(rows[11]["depth"], 1)
        self.assertEqual(rows[12]["depth"], 1)
        self.assertEqual(rows[13]["parent_id"], 12)
        self.assertEqual(rows[13]["depth"], 2)
        self.assertEqual(rows[13]["root_id"], 10)

    def test_blueprint_flag(self):
        payload = [{"item_id": 20, "type_id": 681, "location_id": 1,
                    "is_blueprint_copy": True, "quantity": -1}]
        rows = flatten_assets(payload)
        self.assertTrue(rows[0]["blueprint_copy"])
        self.assertFalse(rows[0]["is_singleton"])

    def test_garbage_skipped(self):
        self.assertEqual(flatten_assets([{"no_item": 1}, "x", None]), [])


if __name__ == "__main__":
    unittest.main()