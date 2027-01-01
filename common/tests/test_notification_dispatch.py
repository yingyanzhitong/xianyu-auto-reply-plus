import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "websocket"))

from app.services.xianyu.notification_manager import NotificationManager  # noqa: E402
from app.services.xianyu.auto_reply_service import AutoReplyService  # noqa: E402
from app.services.xianyu.xianyu_async import XianyuAsync  # noqa: E402


class NotificationDispatchTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # 通知回归测试只使用固定商品缓存，不访问真实数据库。
        item_patch = patch("common.db.compat.db_manager.get_item_info", return_value={"item_title": "测试商品"})
        self.item_lookup = item_patch.start()
        self.addCleanup(item_patch.stop)

    async def test_chat_and_system_switches_are_independent_in_both_senders(self):
        settings = [
            ({}, True, True),
            ({"chat_enabled": False}, False, False),
            ({"chat_enabled": False, "system_enabled": True}, False, True),
            ({"chat_enabled": True, "system_enabled": False}, True, False),
            ({"chat_enabled": False, "system_enabled": False}, False, False),
        ]
        messages = [
            ("你好", False),
            ("https://example.com/buyer-photo.jpg", False),
            ("请问待付款订单能取消吗", False),
            ("[我已拍下，待付款]", True),
            ("买家已拍下，待付款", True),
            ("[买家申请退款]", True),
        ]
        for sender in ("auto_reply", "manager"):
            for index, (settings_config, chat_enabled, system_enabled) in enumerate(settings):
                config = {**settings_config, "chat_template": "{{message}}|{{商品名称}}"}
                with patch("common.db.compat.db_manager.get_account_notifications", return_value=[
                    {"enabled": True, "channel_type": "bark", "channel_config": config}
                ]), patch("common.db.compat.db_manager.get_cookie_details", return_value={}), patch(
                    "common.db.compat.db_manager.get_message_filter_keywords", return_value=[]
                ), patch("common.utils.notification_utils.send_bark_notification", new=AsyncMock()) as auto_send, patch(
                    "app.services.xianyu.notification_manager.send_bark_notification", new=AsyncMock()
                ) as manager_send:
                    account_id = f"seller-kind-{sender}-{index}"
                    service = AutoReplyService(account_id, SimpleNamespace(myid="seller"))
                    manager = NotificationManager(account_id)
                    send = auto_send if sender == "auto_reply" else manager_send
                    for message, is_system in messages:
                        with self.subTest(sender=sender, config=settings_config, message=message):
                            send.reset_mock()
                            if sender == "auto_reply":
                                await service._send_notification("买家", "buyer", message, "chat", "item", "时间")
                            else:
                                await manager.send_notification("买家", "buyer", message, "item", "chat")
                            should_notify = system_enabled if is_system else chat_enabled
                            if should_notify:
                                send.assert_awaited_once()
                                self.assertEqual(send.await_args.args[1], f"{message}|测试商品")
                            else:
                                send.assert_not_awaited()

    async def test_pending_payment_notification_keeps_chat_log_and_skips_auto_reply(self):
        service = AutoReplyService("seller", SimpleNamespace(myid="seller"))
        service.get_filter_keywords = AsyncMock(return_value=[])
        service.get_reply = AsyncMock()
        service._record_auto_reply_log = AsyncMock()
        config = {"chat_enabled": False, "system_enabled": True}
        with patch("common.db.compat.db_manager.get_account_notifications", return_value=[
            {"enabled": True, "channel_type": "bark", "channel_config": config}
        ]), patch("common.db.compat.db_manager.get_cookie_details", return_value={}), patch(
            "common.utils.notification_utils.send_bark_notification", new=AsyncMock()
        ) as send:
            message = "[我已拍下，待付款]"
            payload = {"send_user_id": "buyer", "send_message": message, "chat_id": "chat", "item_id": "item"}
            await service.handle_chat_message(payload, None)
            send.assert_awaited_once()
            self.assertIn(message, send.await_args.args[1])
            service.get_reply.assert_not_awaited()
            self.assertEqual(service._record_auto_reply_log.await_args.args[0]["source_message"], message)

            send.reset_mock()
            service.get_filter_keywords.return_value = ["待付款"]
            await service.handle_chat_message(payload, None)
            send.assert_not_awaited()

    async def test_type_switch_only_suppresses_selected_type(self):
        manager = NotificationManager("seller")
        channels = [{"enabled": True, "channel_type": "bark", "channel_config": {"chat_enabled": False}}]
        with patch("app.services.xianyu.notification_manager.send_bark_notification", new=AsyncMock(return_value=True)) as send:
            await manager._send_to_channels(channels, "聊天", template_type="chat")
            send.assert_not_awaited()
            await manager._send_to_channels(channels, "发货", template_type="delivery")
            send.assert_awaited_once()
        for template_type in ("delivery", "account"):
            channels[0]["channel_config"] = {f"{template_type}_enabled": False}
            with patch("app.services.xianyu.notification_manager.send_bark_notification", new=AsyncMock()) as send:
                await manager._send_to_channels(channels, "关闭通知", template_type=template_type)
                send.assert_not_awaited()

    async def test_auto_reply_honors_chat_switch_and_resolves_item_name(self):
        service = object.__new__(AutoReplyService)
        service.cookie_id = "seller"
        config = {"chat_enabled": False, "chat_template": "{{商品名称}}|{{item_name}}"}
        with patch("common.db.compat.db_manager.get_account_notifications", return_value=[
            {"enabled": True, "channel_type": "bark", "channel_config": config}
        ]), patch("common.db.compat.db_manager.get_cookie_details", return_value={}), patch(
            "common.utils.notification_utils.send_bark_notification", new=AsyncMock(return_value=True)
        ) as send:
            await service._send_notification("买家", "buyer", "你好", "chat", "item", "时间")
            send.assert_not_awaited()
            config["chat_enabled"] = True
            await service._send_notification("买家", "buyer", "你好", "chat", "item", "时间")
            self.assertEqual(send.await_args.args[1], "测试商品|测试商品")
        self.item_lookup.assert_called_with("seller", "item")

    async def test_channels_render_their_own_chat_templates(self):
        manager = NotificationManager("seller")
        notifications = [
            {
                "enabled": True,
                "channel_type": "bark",
                "channel_config": {"device_key": "a", "chat_template": "买家={{buyer_nick}}"},
            },
            {
                "enabled": True,
                "channel_type": "feishu",
                "channel_config": {"webhook_url": "https://example.com", "chat_template": "消息={{message}}"},
            },
        ]

        with patch(
            "app.services.xianyu.notification_manager.send_bark_notification",
            new=AsyncMock(return_value=True),
        ) as bark_send, patch(
            "app.services.xianyu.notification_manager.send_feishu_notification",
            new=AsyncMock(return_value=True),
        ) as feishu_send:
            await manager._send_to_channels(
                notifications,
                "系统默认正文",
                template_type="chat",
                template_context={"buyer_nick": "小王", "message": "你好"},
            )

        self.assertEqual(bark_send.await_args.args[1], "买家=小王")
        self.assertEqual(feishu_send.await_args.args[1], "消息=你好")

    async def test_delivery_template_uses_order_nickname_amount_and_quantity(self):
        manager = NotificationManager("seller")
        with patch("common.db.compat.db_manager.get_message_filter_keywords", return_value=[]), patch(
            "common.db.compat.db_manager.get_account_notifications",
            return_value=[
                {
                    "enabled": True,
                    "channel_type": "bark",
                    "channel_config": {
                        "device_key": "a",
                        "delivery_template": "{{buyer_nick}}|{{amount}}|{{quantity}}|{{result}}|{{商品名称}}",
                    },
                }
            ],
        ), patch(
            "common.db.compat.db_manager.get_cookie_details",
            return_value={"remark": "主账号"},
        ), patch(
            "common.db.compat.db_manager.get_order_by_id",
            return_value={"buyer_fish_nick": "金鱼小姐21", "amount": "2", "quantity": 1},
        ), patch(
            "app.services.xianyu.notification_manager.send_bark_notification",
            new=AsyncMock(return_value=True),
        ) as bark_send:
            await manager.send_delivery_failure_notification(
                "等待你发货",
                "342188141",
                "1071626525089",
                "发货成功",
                "chat-1",
                order_id="order-1",
            )

        self.assertEqual(bark_send.await_args.args[1], "金鱼小姐21|¥2.00|1|发货成功|测试商品")

    async def test_auto_reply_service_uses_chat_template(self):
        service = object.__new__(AutoReplyService)
        service.cookie_id = "seller"
        with patch(
            "common.db.compat.db_manager.get_account_notifications",
            return_value=[
                {
                    "enabled": True,
                    "channel_type": "bark",
                    "channel_config": {"device_key": "a", "chat_template": "{{buyer_nick}}: {{message}}|{{reply}}|{{ai_reply}}|{{ai_reply_status}}"},
                }
            ],
        ), patch(
            "common.db.compat.db_manager.get_cookie_details",
            return_value={"remark": "主账号"},
        ), patch(
            "common.utils.notification_utils.send_bark_notification",
            new=AsyncMock(return_value=True),
        ) as bark_send:
            await service._send_notification(
                "小王", "buyer-1", "你好", "chat-1", "item-1", "2026-08-11 11:00:00",
                reply="您好，请问有什么可以帮您？",
                ai_reply="您好，请问有什么可以帮您？",
                ai_reply_status="已禁止（买家已下单）",
            )

        self.assertEqual(
            bark_send.await_args.args[1],
            "小王: 你好|您好，请问有什么可以帮您？|您好，请问有什么可以帮您？|已禁止（买家已下单）",
        )

    def test_ai_reply_status_describes_prohibited_reasons(self):
        self.assertEqual(
            AutoReplyService._get_ai_reply_status({"context_snapshot": {"ai_blocked_reason": "ordered_user"}}),
            "已禁止（买家已下单）",
        )
        self.assertEqual(
            AutoReplyService._get_ai_reply_status({"context_snapshot": {"ai_blocked_reason": "ordered_item"}}),
            "已禁止（买家已下单当前商品）",
        )
        self.assertEqual(
            AutoReplyService._get_ai_reply_status(
                {
                    "context_snapshot": {
                        "ai_blocked_reason": "manual_reply_pause",
                        "manual_reply_ai_pause_ends_at": "2026-08-13 12:00:00",
                    }
                }
            ),
            "已暂停（人工回复介入，恢复时间：2026-08-13 12:00:00）",
        )

    async def test_account_template_receives_verification_link(self):
        manager = NotificationManager("seller-account-template")
        with patch(
            "common.db.compat.db_manager.get_account_notifications",
            return_value=[
                {
                    "enabled": True,
                    "channel_type": "email",
                    "channel_config": {"account_template": "{{title}}|{{detail}}|{{verification_url}}"},
                }
            ],
        ), patch(
            "common.db.compat.db_manager.get_cookie_details",
            return_value={"remark": "主账号"},
        ), patch(
            "app.services.xianyu.notification_manager.send_email_notification",
            new=AsyncMock(return_value=True),
        ) as email_send:
            await manager.send_token_refresh_notification(
                "请完成人脸验证",
                "face_verification_required",
                verification_url="https://example.com/verify",
            )

        self.assertEqual(
            email_send.await_args.args[1],
            "⚠️ 需要人脸验证|请完成人脸验证|https://example.com/verify",
        )

    async def test_account_template_preserves_email_attachment(self):
        manager = NotificationManager("seller")
        with patch(
            "app.services.xianyu.notification_manager.send_email_notification",
            new=AsyncMock(return_value=True),
        ) as email_send:
            await manager._send_to_channels(
                [
                    {
                        "enabled": True,
                        "channel_type": "email",
                        "channel_config": {"account_template": "{{title}}: {{detail}}"},
                    }
                ],
                "系统默认正文",
                attachment_path="/tmp/captcha.png",
                template_type="account",
                template_context={"title": "需要验证", "detail": "请完成人脸验证"},
            )

        self.assertEqual(email_send.await_args.args[1], "需要验证: 请完成人脸验证")
        self.assertEqual(email_send.await_args.args[2], "/tmp/captcha.png")


class PaidDeliveryRoutingTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.live = object.__new__(XianyuAsync)
        self.live.cookie_id = "seller-paid-routing"
        self.live.myid = "seller-user"
        self.live._process_order_status = AsyncMock()
        self.live._process_refund_status = AsyncMock()
        self.live.is_auto_confirm_enabled = lambda: self.auto_confirm
        self.live.is_only_send_card_enabled = lambda: False
        self.live._extract_order_id = lambda message: "order-paid"
        self.live._record_auto_confirm_disabled_reason = AsyncMock()
        self.auto_confirm = True
        self.route = "chat"
        self.callbacks = {}
        self.handler = SimpleNamespace(
            set_chat_message_handler=lambda callback: self.callbacks.update(chat=callback),
            set_card_message_handler=lambda callback: None,
            set_card_update_message_handler=lambda callback: self.callbacks.update(card_update=callback),
            handle_message=AsyncMock(side_effect=self.dispatch),
        )
        self.service = AutoReplyService(self.live.cookie_id, self.live)
        self.service.get_filter_keywords = AsyncMock(return_value=[])
        self.service.get_reply = AsyncMock()
        self.service._record_auto_reply_log = AsyncMock()
        self.live._handle_auto_delivery_from_message = AsyncMock(side_effect=self.deliver_successfully)
        self.payload = {
            "send_user_id": "buyer", "send_user_name": "测试买家", "chat_id": "chat-paid",
            "item_id": "item-paid", "msg_time": "2026-10-27 12:00:00",
            "send_message": "[我已付款，等待你发货]", "is_plain_text": False,
            "raw_message": {},
        }
        self.config = {
            "chat_enabled": False, "system_enabled": True, "delivery_enabled": True,
            "chat_template": "系统|{{message}}", "delivery_template": "结果|{{result}}",
        }
        self.messages = []
        self.channels = [{"channel_id": 1, "enabled": True, "channel_type": "bark", "channel_config": self.config}]
        patches = [
            ("app.services.xianyu.message_handler.MessageHandler", {"return_value": self.handler}),
            ("app.services.xianyu.auto_reply_service.AutoReplyService", {"return_value": self.service}),
            ("common.db.compat.db_manager.get_account_notifications", {"return_value": self.channels}),
            ("common.db.compat.db_manager.get_cookie_details", {"return_value": {}}),
            ("common.db.compat.db_manager.get_item_info", {"return_value": {"item_title": "测试商品"}}),
            ("common.db.compat.db_manager.get_message_filter_keywords", {"return_value": []}),
            ("common.db.compat.db_manager.get_order_by_id", {"return_value": {"quantity": 1}}),
            ("common.utils.notification_utils.send_bark_notification", {"new": AsyncMock(side_effect=self.record_notification)}),
            ("app.services.xianyu.notification_manager.send_bark_notification", {"new": AsyncMock(side_effect=self.record_notification)}),
        ]
        for target, kwargs in patches:
            patcher = patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def dispatch(self, message, websocket):
        await self.callbacks[self.route](self.payload, websocket)

    async def record_notification(self, config, message):
        self.messages.append(message)
        return True

    async def deliver_successfully(self, parsed_message, websocket):
        await NotificationManager(self.live.cookie_id).send_delivery_failure_notification(
            "测试买家", "buyer", "item-paid", "发货成功", "chat-paid", order_id="order-paid",
        )

    async def advance(self, seconds):
        # 先注册定时器，推进虚拟时间后等待到期回调及其唤醒的发送任务。
        await asyncio.sleep(0)
        self.clock.return_value += seconds
        loop = asyncio.get_running_loop()
        tick = loop.create_future()
        loop.call_later(0, tick.set_result, None)
        await tick
        await asyncio.sleep(0)

    def enable_merge(self):
        self.config["order_merge_enabled"] = True
        loop = asyncio.get_running_loop()
        self.enterContext(patch.object(loop, "slow_callback_duration", float("inf")))
        self.clock = self.enterContext(patch.object(loop, "time", return_value=loop.time()))

    async def test_order_merge_restarts_after_each_notice_without_delaying_delivery(self):
        self.enable_merge()
        self.payload["send_message"] = "[我已拍下，待付款]"
        await self.live.handle_message({}, None)
        await self.advance(8)
        self.route = "card_update"
        self.payload["send_message"] = "[我已付款，等待你发货]"
        await self.live.handle_message({}, None)
        self.live._handle_auto_delivery_from_message.assert_awaited_once()
        await self.advance(59)
        self.assertEqual(self.messages, [])
        await self.advance(1)
        self.assertEqual(self.messages, ["结果|发货成功"])

    async def test_payment_and_delivery_14_seconds_apart_only_send_delivery(self):
        self.enable_merge()
        self.auto_confirm = False
        self.payload["send_message"] = "[我已拍下，待付款]"
        await self.live.handle_message({}, None)
        await self.advance(8)
        self.payload["send_message"] = "[我已付款，等待你发货]"
        await self.live.handle_message({}, None)
        await self.advance(14)
        await self.deliver_successfully(None, None)
        await self.advance(59)
        self.assertEqual(self.messages, [])
        await self.advance(1)
        self.assertEqual(self.messages, ["结果|发货成功"])

    async def test_payment_and_delivery_over_a_minute_apart_both_arrive(self):
        self.enable_merge()
        self.auto_confirm = False
        await self.live.handle_message({}, None)
        await self.advance(61)
        self.assertEqual(self.messages, ["系统|[我已付款，等待你发货]"])
        await self.deliver_successfully(None, None)
        await self.advance(60)
        self.assertEqual(self.messages, ["系统|[我已付款，等待你发货]", "结果|发货成功"])

    async def test_order_links_merge_across_routes_but_refunds_stay_immediate(self):
        self.enable_merge()
        self.auto_confirm = False
        del self.live._extract_order_id  # 使用实际订单号提取逻辑
        self.payload.update(send_message="[我已拍下，待付款]", raw_message={
            "1": {"6": {"3": {"5": '{"dxCard":{"item":{"main":{"targetUrl":"order_detail?id=12345678901"}}}}'}}},
        })
        await self.live.handle_message({}, None)
        await self.advance(8)
        self.route = "card_update"
        self.payload.update(send_message="[我已付款，等待你发货]", raw_message={
            "4": {"targetUrl": "order?orderId=12345678901"},
        })
        await self.live.handle_message({}, None)
        await self.advance(8)
        self.payload["send_message"] = "[买家申请退款]"
        await self.live.handle_message({}, None)
        self.assertEqual(self.messages, ["系统|[买家申请退款]"])
        await self.advance(52)
        self.assertEqual(self.messages, ["系统|[买家申请退款]", "系统|[我已付款，等待你发货]"])

    async def test_order_merge_is_per_channel_account_and_order(self):
        self.enable_merge()
        self.channels.append({**self.channels[0], "channel_id": 2, "channel_config": {
            **self.config, "chat_template": "渠道2|{{message}}",
        }})
        self.channels.append({**self.channels[0], "channel_id": 3, "channel_config": {
            "chat_template": "即时|{{message}}",
        }})
        for account, order in [("seller-a", "1"), ("seller-a", "2"), ("seller-b", "1")]:
            await NotificationManager(account).send_notification(
                "买家", "buyer", "[我已拍下，待付款]", "item", "chat", order_id=order,
            )
        self.assertEqual(self.messages, ["即时|[我已拍下，待付款]"] * 3)
        await self.advance(60)
        self.assertCountEqual(self.messages[3:], ["系统|[我已拍下，待付款]", "渠道2|[我已拍下，待付款]"] * 3)

    async def test_disabled_delivery_and_unrelated_messages_do_not_replace_payment(self):
        self.enable_merge()
        self.config.update(delivery_enabled=False, chat_enabled=True)
        await self.live.handle_message({}, None)
        self.live._extract_order_id = lambda message: ""
        self.payload["send_message"] = "[我已拍下，待付款]"
        await self.live.handle_message({}, None)
        await self.service._send_notification("买家", "buyer", "你好", "chat", "item", "时间")
        self.assertEqual(self.messages, ["系统|[我已拍下，待付款]", "系统|你好"])
        await self.advance(60)
        self.assertEqual(self.messages[-1], "系统|[我已付款，等待你发货]")

    async def test_both_payment_routes_send_system_notice_then_delivery_result(self):
        for route in ("chat", "card_update"):
            with self.subTest(route=route):
                self.route = route
                self.messages.clear()
                self.live._handle_auto_delivery_from_message.reset_mock()
                await self.live.handle_message({}, None)
                self.assertEqual(self.messages, ["系统|[我已付款，等待你发货]", "结果|发货成功"])
                self.live._handle_auto_delivery_from_message.assert_awaited_once()
                self.service.get_reply.assert_not_awaited()

    async def test_payment_notices_respect_independent_switches_and_filter(self):
        for route in ("chat", "card_update"):
            self.route = route
            for system, delivery, filtered, expected in [
                (False, True, False, ["结果|发货成功"]),
                (True, False, False, ["系统|[我已付款，等待你发货]"]),
                (False, False, False, []),
                (True, True, True, ["结果|发货成功"]),
            ]:
                with self.subTest(route=route, system=system, delivery=delivery, filtered=filtered):
                    self.messages.clear()
                    self.config.update(system_enabled=system, delivery_enabled=delivery)
                    self.service.get_filter_keywords.return_value = ["等待你发货"] if filtered else []
                    await self.live.handle_message({}, None)
                    self.assertEqual(self.messages, expected)

    async def test_auto_confirm_disabled_still_notifies_payment_without_delivery(self):
        self.auto_confirm = False
        for route in ("chat", "card_update"):
            with self.subTest(route=route):
                self.route = route
                self.messages.clear()
                await self.live.handle_message({}, None)
                self.assertEqual(self.messages, ["系统|[我已付款，等待你发货]"])
                self.live._handle_auto_delivery_from_message.assert_not_awaited()

    async def test_payment_notification_error_does_not_prevent_delivery(self):
        with patch("common.utils.notification_utils.send_bark_notification",
                   new=AsyncMock(side_effect=RuntimeError("通知服务超时"))):
            for route in ("chat", "card_update"):
                with self.subTest(route=route):
                    self.route = route
                    self.messages.clear()
                    self.live._handle_auto_delivery_from_message.reset_mock()
                    await self.live.handle_message({}, None)
                    self.live._handle_auto_delivery_from_message.assert_awaited_once()
                    self.assertEqual(self.messages, ["结果|发货成功"])

    async def test_shipped_update_and_plain_text_do_not_start_a_new_delivery(self):
        for route in ("chat", "card_update"):
            self.route = route
            self.payload.update(send_message="[你已发货]", is_plain_text=False)
            await self.live.handle_message({}, None)
            self.assertEqual(self.messages[-1], "系统|[你已发货]")
            self.payload.update(send_message="[我已付款，等待你发货]", is_plain_text=True)
            self.messages.clear()
            await self.live.handle_message({}, None)
            self.assertEqual(self.messages, [])
            self.live._handle_auto_delivery_from_message.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
