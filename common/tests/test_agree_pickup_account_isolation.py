"""同意后发货使用同号跨账号订单验证读取、落库和耗卡隔离。"""
from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session

from common.models.card import Card
from common.models.xy_order import XYOrder
from common.services.agree_pickup_delivery import consume_card_and_record, read_order_snapshot


MODULE = "common.services.agree_pickup_delivery"


@compiles(LONGTEXT, "sqlite")
def _sqlite_longtext(_type, _compiler, **_kwargs):
    return "TEXT"


class AgreePickupAccountIsolationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        XYOrder.__table__.create(engine)
        Card.__table__.create(engine)
        self.db = Session(engine)
        self.addCleanup(engine.dispose)
        self.addCleanup(self.db.close)
        self.orders = []
        for index, account in enumerate(("seller-a", "seller-b"), 1):
            order = XYOrder(id=index, owner_id=index, account_id=account, order_no="same-order",
                            status="pending_ship", item_id=f"item-{index}", quantity=1)
            self.orders.append(order)
            self.db.add(order)
            self.db.add(Card(id=index, user_id=index, name="自有卡券", type="text", enabled=True,
                             text_content=f"content-{index}"))
        self.db.commit()
        session = SimpleNamespace(execute=AsyncMock(side_effect=self.db.execute),
                                  commit=AsyncMock(side_effect=self.db.commit),
                                  rollback=AsyncMock(side_effect=self.db.rollback))

        @asynccontextmanager
        async def session_maker():
            yield session

        patcher = patch(f"{MODULE}.async_session_maker", session_maker)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_same_order_number_resolves_to_requested_account(self):
        for index, account in enumerate(("seller-a", "seller-b"), 1):
            snapshot = await read_order_snapshot("same-order", account)
            self.assertEqual(snapshot["id"], index)
            self.assertEqual(snapshot["owner_id"], index)
            self.assertEqual(snapshot["item_id"], f"item-{index}")
        self.assertIsNone(await read_order_snapshot("same-order", "missing"))

    async def test_delivery_only_updates_requested_account_and_does_not_consume_twice(self):
        with patch(f"{MODULE}.build_delivery_content", new=AsyncMock(return_value="content-b")) as consume:
            result = await consume_card_and_record("same-order", 2, 1, {}, account_id="seller-b")
            self.assertEqual(result, (True, "发货成功", "content-b"))
            self.assertEqual(self.orders[0].status, "pending_ship")
            self.assertFalse(self.orders[0].agree_deliver_agreed)
            self.assertEqual(self.orders[1].status, "shipped")
            self.assertTrue(self.orders[1].agree_deliver_agreed)
            self.assertTrue(self.orders[1].card_only_delivered)
            again = await consume_card_and_record("same-order", 2, 1, {}, account_id="seller-b")
            self.assertEqual(again[2], "content-b")
            consume.assert_awaited_once()

    async def test_another_users_card_cannot_be_consumed(self):
        with patch(f"{MODULE}.build_delivery_content", new=AsyncMock()) as consume:
            result = await consume_card_and_record("same-order", 1, 1, {}, account_id="seller-b")
            self.assertFalse(result[0])
            consume.assert_not_awaited()
            self.assertFalse(self.orders[1].agree_deliver_agreed)

    async def test_unknown_account_does_not_fall_back_to_another_order(self):
        with patch(f"{MODULE}.build_delivery_content", new=AsyncMock()) as consume:
            result = await consume_card_and_record("same-order", 1, 1, {}, account_id="missing")
            self.assertEqual(result, (False, "订单不存在", None))
            consume.assert_not_awaited()
