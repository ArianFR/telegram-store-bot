import pathlib
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from main import app
from app.bot.bot_instance import (
    bot,
    get_cached_bot_username,
    reset_cached_bot_username,
    set_cached_bot_username,
)
from app.config import settings
from app.database import get_session_context, init_db
from app.models.order import OrderStatus
from app.models.product import Product


class TestBotPerformanceAndStability(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reset_cached_bot_username()

    def tearDown(self):
        reset_cached_bot_username()

    def test_aiogram_session_uses_ipv4_and_short_keepalive(self):
        conn_init = bot.session._connector_init
        self.assertEqual(conn_init.get("family"), socket.AF_INET)
        self.assertEqual(conn_init.get("keepalive_timeout"), 20)
        self.assertTrue(conn_init.get("enable_cleanup_closed"))

    async def test_cached_bot_username_calls_get_me_once(self):
        orig_env = settings.TELEGRAM_BOT_USERNAME
        try:
            settings.TELEGRAM_BOT_USERNAME = ""
            fake_bot = SimpleNamespace(
                token="999999999:valid_token_for_test",
                get_me=AsyncMock(return_value=SimpleNamespace(username="MockSpotBot")),
            )
            first = await get_cached_bot_username(fake_bot)
            second = await get_cached_bot_username(fake_bot)
            self.assertEqual(first, "MockSpotBot")
            self.assertEqual(second, "MockSpotBot")
            fake_bot.get_me.assert_awaited_once()
        finally:
            settings.TELEGRAM_BOT_USERNAME = orig_env

    async def test_cached_bot_username_uses_env_without_network(self):
        orig_env = settings.TELEGRAM_BOT_USERNAME
        try:
            settings.TELEGRAM_BOT_USERNAME = "@EnvSpotBot"
            fake_bot = SimpleNamespace(
                token="999999999:valid_token_for_test",
                get_me=AsyncMock(),
            )
            res = await get_cached_bot_username(fake_bot)
            self.assertEqual(res, "EnvSpotBot")
            fake_bot.get_me.assert_not_awaited()
        finally:
            settings.TELEGRAM_BOT_USERNAME = orig_env

    def test_wallet_referral_has_no_invalid_order_status_completed(self):
        src = pathlib.Path("app/bot/handlers/wallet_referral.py").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("OrderStatus.COMPLETED", src)
        for status_name in ("APPROVED", "PROCESSING", "SHIPPED"):
            self.assertTrue(hasattr(OrderStatus, status_name))

    async def test_bootstrap_preserves_static_spotibuy_svg_paths(self):
        sample = Product(
            title="SpotiBuy Family Test",
            image_url="/static/images/spotibuy/spotify-family.svg",
            is_active=True,
            current_price_irr=250000,
        )
        self.assertEqual(
            sample.display_image_url, "/static/images/spotibuy/spotify-family.svg"
        )

        await init_db()
        set_cached_bot_username("IrSpotibuybot")
        async with get_session_context() as session:
            session.add(sample)
            await session.flush()
            created_id = sample.id

        try:
            with TestClient(app) as client:
                res = client.get("/api/webapp/bootstrap")
                self.assertEqual(res.status_code, 200)
                data = res.json()
                self.assertEqual(data.get("bot_username"), "IrSpotibuybot")
                matched = [
                    p for p in data.get("products", []) if p.get("id") == created_id
                ]
                self.assertEqual(len(matched), 1)
                self.assertEqual(
                    matched[0].get("image_url"),
                    "/static/images/spotibuy/spotify-family.svg",
                )
        finally:
            async with get_session_context() as session:
                obj = await session.get(Product, created_id)
                if obj:
                    await session.delete(obj)
