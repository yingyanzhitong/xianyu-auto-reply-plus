"""人工回复 AI 精确暂停的源码契约回归测试。"""
from __future__ import annotations

import ast
from contextlib import asynccontextmanager
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "websocket"))

from app.services.xianyu.resource_manager import AutoReplyPauseManager
from app.services.xianyu.auto_reply_service import AutoReplyService


def _function_source(path: Path, class_name: str, function_name: str) -> str:
    source = path.read_text(encoding="utf-8-sig")
    module = ast.parse(source)
    for node in module.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name == function_name:
                    return ast.get_source_segment(source, child) or ""
    raise AssertionError(f"未找到 {class_name}.{function_name}")


class ManualAiReplyPauseTest(unittest.TestCase):
    def test_pause_key_includes_account_buyer_and_item(self):
        manager = AutoReplyPauseManager()
        with patch("app.services.xianyu.resource_manager.time.time", return_value=1000):
            manager.remember_buyer_context("chat", "seller-a", "buyer", "item-a")
            self.assertEqual(manager.pause_ai_reply_for_manual_message("chat", "seller-a", "", 10),
                             ("buyer", "item-a"))
            self.assertTrue(manager.is_ai_reply_paused("seller-a", "buyer", "item-a"))
            for key in (("seller-b", "buyer", "item-a"), ("seller-a", "other", "item-a"),
                        ("seller-a", "buyer", "item-b")):
                self.assertFalse(manager.is_ai_reply_paused(*key))
            self.assertFalse(manager.paused_chats)

        with patch("app.services.xianyu.resource_manager.time.time", return_value=1300):
            manager.pause_ai_reply_for_manual_message("chat", "seller-a", "item-a", 10)
        with patch("app.services.xianyu.resource_manager.time.time", return_value=1601):
            self.assertTrue(manager.is_ai_reply_paused("seller-a", "buyer", "item-a"))
        with patch("app.services.xianyu.resource_manager.time.time", return_value=1901):
            self.assertFalse(manager.is_ai_reply_paused("seller-a", "buyer", "item-a"))

    def test_ai_only_pause_is_configurable_and_checked_before_sending(self):
        schema = (ROOT / "common/schemas/ai_reply.py").read_text(encoding="utf-8")
        auto_reply = (ROOT / "websocket/app/services/xianyu/auto_reply_service.py").read_text(encoding="utf-8")
        ai_engine = (ROOT / "websocket/app/services/xianyu/ai_reply_engine.py").read_text(encoding="utf-8")
        frontend = (ROOT / "frontend/src/pages/accounts/Accounts.tsx").read_text(encoding="utf-8")

        self.assertIn("manual_reply_ai_pause_enabled", schema)
        self.assertIn("manual_reply_ai_pause_minutes", schema)
        self.assertIn("get_remaining_ai_pause_time", auto_reply)
        self.assertIn("is_ai_reply_paused(cookie_id, user_id, item_id)", ai_engine)
        self.assertIn("人工回复后暂停 AI", frontend)

    def test_paused_ai_reply_is_recorded_as_a_dedicated_log(self):
        auto_reply = (ROOT / "websocket/app/services/xianyu/auto_reply_service.py").read_text(encoding="utf-8")
        frontend = (ROOT / "frontend/src/pages/autoReplyLogs/AutoReplyLogs.tsx").read_text(encoding="utf-8")

        self.assertIn("_record_manual_reply_ai_paused_log", auto_reply)
        self.assertIn('\"reply_strategy\": \"ai\"', auto_reply)
        self.assertIn('\"matched_rule_type\": \"ai\"', auto_reply)
        self.assertIn('\"send_status\": \"paused\"', auto_reply)
        self.assertIn(
            'f\"暂停ai回复{pause_minutes}分钟，预计恢复时间：{pause_end_time}\"',
            auto_reply,
        )
        self.assertIn("paused: '暂停回复'", frontend)

    def test_manual_pause_recovers_buyer_context_after_websocket_restart(self):
        auto_reply = (ROOT / "websocket/app/services/xianyu/auto_reply_service.py").read_text(encoding="utf-8")

        self.assertIn("from common.models.auto_reply_message_log import XYAutoReplyMessageLog", auto_reply)
        self.assertIn("async def _restore_buyer_context_from_logs", auto_reply)
        self.assertIn("XYAutoReplyMessageLog.account_id == self.cookie_id", auto_reply)
        self.assertIn("XYAutoReplyMessageLog.chat_id == normalized_chat_id", auto_reply)
        self.assertIn("XYAutoReplyMessageLog.sender_user_id != normalized_seller_id", auto_reply)
        self.assertIn("await self._restore_buyer_context_from_logs(", auto_reply)
        self.assertIn("pause_manager.remember_buyer_context(", auto_reply)


class ManualAiReplyRestartTest(unittest.IsolatedAsyncioTestCase):
    async def test_restart_recovers_buyer_and_pauses_only_the_current_account_and_item(self):
        manager = AutoReplyPauseManager()
        service = object.__new__(AutoReplyService)
        service.cookie_id = "seller-a"
        service.xianyu_instance = SimpleNamespace(myid="seller-user")
        session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
            first=lambda: ("buyer", "item-a"))))

        @asynccontextmanager
        async def session_maker():
            yield session

        engine = SimpleNamespace(get_ai_settings=AsyncMock(return_value={
            "manual_reply_ai_pause_enabled": True, "manual_reply_ai_pause_minutes": 10,
        }))
        payload = {}
        with patch("app.services.xianyu.auto_reply_service.pause_manager", manager), patch(
            "app.services.xianyu.auto_reply_service.async_session_maker", session_maker
        ), patch("app.services.xianyu.ai_reply_engine.get_ai_reply_engine", return_value=engine):
            self.assertTrue(await service._pause_ai_reply_after_manual_message("chat", "", payload))
        self.assertTrue(manager.is_ai_reply_paused("seller-a", "buyer", "item-a"))
        self.assertFalse(manager.is_ai_reply_paused("seller-b", "buyer", "item-a"))
        self.assertFalse(manager.is_ai_reply_paused("seller-a", "buyer", "item-b"))
        self.assertEqual(payload["context_snapshot"]["manual_reply_ai_pause_buyer_id"], "buyer")
        self.assertEqual(payload["context_snapshot"]["manual_reply_ai_pause_item_id"], "item-a")


if __name__ == "__main__":
    unittest.main()
