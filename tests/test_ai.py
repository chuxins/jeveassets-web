"""AI 洞察：上下文提炼、调用失败归类、未配置时的拒绝。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.db import Base
from app.models import Asset, Character, ItemType, Price, User
from app.services import ai as ai_service


def make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


def seed(db):
    user = User(display_name="u", settings_json="{}")
    db.add(user)
    db.flush()
    ch = Character(user_id=user.id, character_id=2124544250, name="cnkiii", device_id="d")
    db.add(ch)
    db.flush()  # 下面要用 ch.id，必须先拿到主键
    db.add_all([
        ItemType(type_id=34, name="Tritanium", name_zh="三钛合金", category_name="Material",
                 base_price=4.0, volume=0.01),
        ItemType(type_id=11393, name="Retribution", name_zh="审判者级", category_name="Ship",
                 base_price=3.3e7, volume=1000.0),
        ItemType(type_id=92956, name="Mystery XL Blueprint", name_zh="神秘XL 蓝图",
                 category_name="Blueprint", base_price=1e10, volume=0.01),
    ])
    db.add_all([
        Asset(character_id=ch.id, item_id=1, type_id=34, location_id=60003760,
              root_location_id=60003760, quantity=100_000, depth=0),
        Asset(character_id=ch.id, item_id=2, type_id=11393, location_id=60003760,
              root_location_id=60003760, quantity=2, depth=0),
        Asset(character_id=ch.id, item_id=3, type_id=92956, location_id=60003760,
              root_location_id=60003760, quantity=3, depth=0),
    ])
    db.add(Price(type_id=34, source="fuzzwork", location_type="region",
                 location_id=10000002, mode="sell_avg", price=5.0))
    db.add(Price(type_id=11393, source="fuzzwork", location_type="region",
                 location_id=10000002, mode="sell_avg", price=3.4e7))
    db.commit()
    return user, ch


class TestContext(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.user, self.ch = seed(self.db)

    def tearDown(self) -> None:
        self.db.close()

    def test_context_has_numbers_and_scope(self) -> None:
        ctx = ai_service.build_context(self.db, [self.ch.id], "sell_avg")
        self.assertEqual(ctx["scope"], "cnkiii")
        self.assertIn("总估值", ctx["text"])
        self.assertIn("品类构成", ctx["text"])
        # 蓝图按「无市价」计 0，所以 3 张蓝图不应抬高总估值
        expected = 100_000 * 5.0 + 2 * 3.4e7
        self.assertAlmostEqual(ctx["total_value"], expected, places=2)
        self.assertIn("no_market", ctx["text"])

    def test_context_is_truncated(self) -> None:
        with patch.object(ai_service.settings, "ai_context_limit", 520, create=False):
            ctx = ai_service.build_context(self.db, [self.ch.id], "sell_avg")
        self.assertLessEqual(len(ctx["text"]), 560)

    def test_empty_scope(self) -> None:
        ctx = ai_service.build_context(self.db, [], "sell_avg")
        self.assertEqual(ctx["facts"], [])


class TestChatAndSummarize(unittest.TestCase):
    def setUp(self) -> None:
        self.db = make_db()
        self.user, self.ch = seed(self.db)
        self.cfg = patch.multiple(
            ai_service.settings,
            ai_base_url="https://example.invalid/v1",
            ai_api_key="sk-test",
            ai_model="test-model",
            create=False,
        )
        self.cfg.start()

    def tearDown(self) -> None:
        self.cfg.stop()
        self.db.close()

    def test_summarize_passes_facts_to_model(self) -> None:
        captured = {}

        def fake_chat(messages):
            captured["messages"] = messages
            return "结论：资产集中在大宗材料。"

        with patch.object(ai_service, "_chat", side_effect=fake_chat):
            result = ai_service.summarize(self.db, [self.ch.id], "sell_avg")

        prompt = captured["messages"][-1]["content"]
        self.assertIn("总估值", prompt)
        self.assertIn("三钛合金", prompt)
        self.assertEqual(result["text"], "结论：资产集中在大宗材料。")
        self.assertEqual(result["model"], "test-model")
        self.assertEqual(result["scope"], "cnkiii")
        # 不能把密钥带进结果
        self.assertNotIn("sk-test", str(result))

    def test_ask_requires_question(self) -> None:
        with self.assertRaises(ai_service.AiError):
            ai_service.ask(self.db, "   ", [self.ch.id], "sell_avg")

    def test_ask_includes_question(self) -> None:
        captured = {}

        def fake_chat(messages):
            captured["prompt"] = messages[-1]["content"]
            return "数据里没有。"

        with patch.object(ai_service, "_chat", side_effect=fake_chat):
            ai_service.ask(self.db, "我亏在哪了？", [self.ch.id], "sell_avg")
        self.assertIn("我亏在哪了", captured["prompt"])

    def test_chat_raises_when_not_configured(self) -> None:
        with patch.multiple(ai_service.settings, ai_base_url="", create=False):
            with self.assertRaises(ai_service.AiError) as ctx:
                ai_service._chat([{"role": "user", "content": "hi"}])
        self.assertIn("未配置", str(ctx.exception))

    def test_chat_maps_http_error(self) -> None:
        import httpx

        class BoomClient:
            def __init__(self, *a, **kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, *a, **kw):
                raise httpx.ConnectError("boom")

        with patch.object(ai_service.httpx, "Client", BoomClient):
            with self.assertRaises(ai_service.AiError) as ctx:
                ai_service._chat([{"role": "user", "content": "hi"}])
        self.assertIn("连不上", str(ctx.exception))


class TestRouteGuard(unittest.TestCase):
    def setUp(self) -> None:
        from app.api.routes import ai as ai_routes

        self.routes = ai_routes
        self.db = make_db()
        self.user, self.ch = seed(self.db)

    def tearDown(self) -> None:
        self.db.close()

    def test_503_when_not_configured(self) -> None:
        with patch.multiple(self.routes.settings, ai_base_url="", create=False):
            with self.assertRaises(HTTPException) as ctx:
                self.routes._scope(self.db, self.user, None, "sell_avg")
        self.assertEqual(ctx.exception.status_code, 503)

    def test_unknown_mode_falls_back(self) -> None:
        with patch.multiple(
            self.routes.settings,
            ai_base_url="https://x/v1", ai_api_key="k", ai_model="m", create=False,
        ):
            ids, mode = self.routes._scope(self.db, self.user, None, "not-a-mode")
        self.assertEqual(mode, "sell_avg")
        self.assertEqual(ids, [self.ch.id])


if __name__ == "__main__":
    unittest.main()
