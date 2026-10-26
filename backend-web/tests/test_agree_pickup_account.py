"""公开提货页将已校验订单的账号传递到内部发货服务。"""
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.services.agree_pickup_service import AgreePickupService
from app.services.websocket_client import WebSocketServiceClient


MODULE = "app.services.agree_pickup_service"


class AgreePickupAccountTest(unittest.IsolatedAsyncioTestCase):
    async def test_validated_account_is_forwarded_for_same_number_orders(self):
        service = AgreePickupService(SimpleNamespace())
        lock = SimpleNamespace(success=True, is_locked_by_other=False, has_error=False)
        with patch(f"{MODULE}.try_acquire_delivery_lock", new=AsyncMock(return_value=lock)), patch(
            f"{MODULE}.release_delivery_lock", new=AsyncMock()
        ) as release, patch(f"{MODULE}.websocket_client.agree_pickup_deliver", new=AsyncMock(
            return_value={"success": True, "data": {"content": "card"}}
        )) as deliver:
            for account in ("seller-a", "seller-b"):
                order = SimpleNamespace(order_no="same-order", account_id=account,
                                        agree_deliver_agreed=False, delivery_content=None)
                service._load_and_validate = AsyncMock(return_value=(True, "", order))
                result = await service.agree("same-order", "1")
                self.assertTrue(result[0])
                deliver.assert_awaited_with("same-order", account)
            self.assertEqual(release.await_count, 2)

    async def test_client_payload_keeps_account_identity(self):
        client = WebSocketServiceClient()
        client.http_client = SimpleNamespace(post=AsyncMock(return_value={"success": True}))
        await client.agree_pickup_deliver("same-order", "seller-b")
        client.http_client.post.assert_awaited_once_with(
            f"{client.base_url}/internal/orders/agree-pickup-deliver",
            json={"order_no": "same-order", "account_id": "seller-b"},
        )
