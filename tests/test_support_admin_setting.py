import unittest
from fastapi.testclient import TestClient

from main import app
from app.config import settings
from app.database import init_db, get_session_context
from app.services.storefront_settings import (
    normalize_telegram_support_id,
    resolve_telegram_support_url,
    update_storefront_settings,
    get_effective_telegram_support,
)


class TestSupportAdminSetting(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()

    def test_normalize_and_resolve_support_id(self):
        self.assertEqual(normalize_telegram_support_id(""), "")
        self.assertEqual(normalize_telegram_support_id(None), "")
        self.assertEqual(normalize_telegram_support_id("@your_support"), "")
        self.assertEqual(normalize_telegram_support_id("your_support"), "")
        self.assertEqual(normalize_telegram_support_id("spotibuy_help"), "@spotibuy_help")
        self.assertEqual(normalize_telegram_support_id("@spotibuy_help"), "@spotibuy_help")
        self.assertEqual(
            normalize_telegram_support_id("https://t.me/spotibuy_help?start=hi"),
            "@spotibuy_help",
        )
        self.assertEqual(
            normalize_telegram_support_id("t.me/spotibuy_help/"), "@spotibuy_help"
        )
        self.assertEqual(normalize_telegram_support_id("123456789"), "123456789")
        self.assertEqual(
            normalize_telegram_support_id("tg://user?id=987654321"), "987654321"
        )

        self.assertEqual(
            resolve_telegram_support_url("@spotibuy_help"),
            "https://t.me/spotibuy_help",
        )
        self.assertEqual(
            resolve_telegram_support_url("https://t.me/spotibuy_help"),
            "https://t.me/spotibuy_help",
        )
        self.assertEqual(
            resolve_telegram_support_url("123456789"), "tg://user?id=123456789"
        )
        self.assertEqual(
            resolve_telegram_support_url("", fallback_bot_username="MyStoreBot"),
            "https://t.me/MyStoreBot",
        )

    async def test_admin_settings_and_storefront_sync_support_id(self):
        orig_support = settings.TELEGRAM_SUPPORT
        orig_admin_domain = settings.ADMIN_DOMAIN
        try:
            with TestClient(app) as client:
                auth_res = client.post(
                    "/admin/login",
                    data={
                        "username": settings.WEB_ADMIN_USERNAME,
                        "password": settings.WEB_ADMIN_PASSWORD,
                    },
                    follow_redirects=False,
                )
                self.assertIn(auth_res.status_code, (302, 307))
                cookies = {
                    "store_admin_session": auth_res.cookies["store_admin_session"]
                }

                # 1. Update via /admin/settings/admins
                save_res = client.post(
                    "/admin/settings/admins",
                    data={
                        "admin_ids": "111222333",
                        "telegram_support": "https://t.me/SpotiBuyCare",
                    },
                    cookies=cookies,
                    follow_redirects=False,
                )
                self.assertIn(save_res.status_code, (302, 303, 307))
                self.assertEqual(settings.TELEGRAM_SUPPORT, "@SpotiBuyCare")

                # 2. Verify reflected in /admin/settings & /admin/storefront
                s_page = client.get("/admin/settings", cookies=cookies)
                self.assertEqual(s_page.status_code, 200)
                self.assertIn("@SpotiBuyCare", s_page.text)

                sf_page = client.get("/admin/storefront", cookies=cookies)
                self.assertEqual(sf_page.status_code, 200)
                self.assertIn("@SpotiBuyCare", sf_page.text)

                # 3. Verify reflected in Mini App bootstrap & page
                boot = client.get("/api/webapp/bootstrap")
                self.assertEqual(boot.status_code, 200)
                b_json = boot.json()
                self.assertEqual(b_json.get("telegram_support"), "@SpotiBuyCare")
                self.assertEqual(
                    b_json.get("telegram_support_url"), "https://t.me/SpotiBuyCare"
                )

                wa = client.get("/webapp")
                self.assertEqual(wa.status_code, 200)
                self.assertIn("@SpotiBuyCare", wa.text)
                self.assertIn("https://t.me/SpotiBuyCare", wa.text)
                self.assertIn("background-color: #0B0B0B;", wa.text)

                # 4. Verify reflected on storefront footer & pitch-black background
                home = client.get("/")
                self.assertEqual(home.status_code, 200)
                self.assertIn("https://t.me/SpotiBuyCare", home.text)
                self.assertIn("background-color: #0B0B0B;", home.text)
                self.assertNotIn("background-color: #ffffff;", home.text)
                self.assertNotIn('href="tel:', home.text)

                # 5. Update via /admin/storefront using numeric ID and check sync back
                sf_post = client.post(
                    "/admin/storefront",
                    data={"telegram_support": "555666777"},
                    cookies=cookies,
                    follow_redirects=False,
                )
                self.assertIn(sf_post.status_code, (302, 303, 307))
                async with get_session_context() as session:
                    eff = await get_effective_telegram_support(session)
                    self.assertEqual(eff, "555666777")

                boot2 = client.get("/api/webapp/bootstrap")
                self.assertEqual(boot2.json().get("telegram_support"), "555666777")
                self.assertEqual(
                    boot2.json().get("telegram_support_url"), "tg://user?id=555666777"
                )

                # 6. Home button on ADMIN_DOMAIN must stay on /?storefront=1
                settings.ADMIN_DOMAIN = "bot.testdomain.com"
                admin_sf = client.get(
                    "/?storefront=1", headers={"host": "bot.testdomain.com"}
                )
                self.assertEqual(admin_sf.status_code, 200)
                self.assertIn('href="/?storefront=1"', admin_sf.text)
                self.assertNotIn('href="/"', admin_sf.text)
        finally:
            settings.TELEGRAM_SUPPORT = orig_support
            settings.ADMIN_DOMAIN = orig_admin_domain
            async with get_session_context() as session:
                await update_storefront_settings(
                    session, {"telegram_support": orig_support}
                )
