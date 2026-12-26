import unittest
from fastapi.testclient import TestClient
from main import app
from app.config import settings


class TestWebAdminAPI(unittest.TestCase):
    def test_routes_with_lifespan(self):
        with TestClient(app) as client:
            # 1. Test root renders storefront homepage
            res = client.get("/", follow_redirects=False)
            self.assertEqual(res.status_code, 200)

            # 2. Test login page renders
            login_res = client.get("/admin/login")
            self.assertEqual(login_res.status_code, 200)
            self.assertIn("ورود به پنل مدیریت", login_res.text)

            # 3. Test wrong login
            wrong_res = client.post(
                "/admin/login", data={"username": "wrong", "password": "wrong"}
            )
            self.assertEqual(wrong_res.status_code, 400)
            self.assertIn("اشتباه است", wrong_res.text)

            # 4. Test valid login and dashboard access
            auth_res = client.post(
                "/admin/login",
                data={
                    "username": settings.WEB_ADMIN_USERNAME,
                    "password": settings.WEB_ADMIN_PASSWORD,
                },
                follow_redirects=False,
            )
            self.assertEqual(auth_res.status_code, 302)
            self.assertIn("store_admin_session", auth_res.cookies)

            cookie_val = auth_res.cookies["store_admin_session"]
            dash_res = client.get(
                "/admin/dashboard", cookies={"store_admin_session": cookie_val}
            )
            self.assertEqual(dash_res.status_code, 200)
            self.assertIn("خلاصه وضعیت فروشگاه", dash_res.text)
            self.assertIn("نرخ دلار", dash_res.text)

            # 5. Test Mini App page renders
            webapp_res = client.get("/webapp")
            self.assertEqual(webapp_res.status_code, 200)
            self.assertIn(settings.STORE_NAME, webapp_res.text)

            # 6. Test Mini App Bootstrap API
            boot_res = client.get("/api/webapp/bootstrap")
            self.assertEqual(boot_res.status_code, 200)
            boot_data = boot_res.json()
            self.assertIn("categories", boot_data)
            self.assertIn("products", boot_data)
            self.assertIn("shipping_methods", boot_data)
            self.assertIn("eur_rate", boot_data)
            self.assertIn("active_gateways", boot_data)
            self.assertEqual(boot_data["shipping_methods"], [])

            # 7. Test Admin Spotify Family Management (replaces old physical shipping)
            fam_res = client.get(
                "/admin/families", cookies={"store_admin_session": cookie_val}
            )
            self.assertEqual(fam_res.status_code, 200)
            self.assertIn("فمیلی", fam_res.text)

            # 8. Test Admin Categorized Payment Accounts (PayPal, Visa, MasterCard)
            cards_res = client.get(
                "/admin/cards?category=PAYPAL",
                cookies={"store_admin_session": cookie_val},
            )
            self.assertEqual(cards_res.status_code, 200)
            self.assertIn("حساب‌های پی‌پال", cards_res.text)

            import uuid

            # Add PayPal Account
            unique_email = f"billing-{uuid.uuid4().hex[:6]}@store.com"
            add_pp = client.post(
                "/admin/cards/add",
                cookies={"store_admin_session": cookie_val},
                data={
                    "gateway_type": "PAYPAL",
                    "currency": "USD",
                    "bank_name": "PayPal Inc.",
                    "cardholder_name": "Store Corp",
                    "card_number": unique_email,
                    "instructions": "Use Goods & Services",
                },
                follow_redirects=False,
            )
            self.assertEqual(add_pp.status_code, 302)


if __name__ == "__main__":
    unittest.main()
