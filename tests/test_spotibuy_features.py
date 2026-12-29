import os
import sys
import uuid
import pytest
import random
import asyncio
from datetime import datetime, timedelta, timezone
from httpx import AsyncClient, ASGITransport
from sqlalchemy.future import select

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from main import app
from app.config import settings
from app.database import init_db, AsyncSessionLocal
from app.models.product import Product, Category
from app.models.order import Order, OrderStatus
from app.models.card import BankCard
from app.models.family import SpotifyFamily
from app.models.subscription import (
    Subscription,
    DigitalVaultItem,
    ServiceType,
    SubscriptionStatus,
)
from app.utils.crypto_vault import encrypt_secret, decrypt_secret, mask_secret
from app.services.fulfillment_service import (
    try_auto_fulfill_digital_order,
    flag_order_credential_issue,
    run_subscription_expiry_maintenance,
)
from app.web.auth import create_access_token
from app.models.admin_user import AdminUser, AdminRole


def test_crypto_vault_roundtrip_and_mask():
    sample_val = f"sample_{uuid.uuid4().hex[:10]}"
    enc = encrypt_secret(sample_val)
    assert enc
    assert enc != sample_val
    assert sample_val not in enc
    assert decrypt_secret(enc) == sample_val
    assert decrypt_secret("enc::invalid-fernet-token") == ""
    assert decrypt_secret("legacy-plaintext") == "legacy-plaintext"
    masked = mask_secret(sample_val)
    assert masked.endswith(sample_val[-2:])
    assert "*" in masked or "•" in masked


def test_spotibuy_checkout_credentials_vault_and_family_categorization():
    asyncio.run(_run_spotibuy_e2e())


async def _run_spotibuy_e2e():
    await init_db()

    uid = uuid.uuid4().hex[:6]
    async with AsyncSessionLocal() as db:
        cat = Category(name=f"Spotify Cat {uid}", is_active=True)
        db.add(cat)
        await db.flush()

        # 1) Spotify upgrade product (requires credentials)
        spotify_prod = Product(
            title=f"اسپاتیفای فمیلی تست {uid}",
            category_id=cat.id,
            service_type=ServiceType.SPOTIFY_UPGRADE.value,
            duration_days=30,
            requires_customer_credentials=True,
            auto_deliver_from_pool=False,
            fixed_price_irr=250000,
            current_price_irr=250000,
            stock_quantity=20,
            is_active=True,
        )
        # 2) VPN product (no credentials needed, auto-deliver from vault)
        vpn_prod = Product(
            title=f"VPN اختصاصی تست {uid}",
            category_id=cat.id,
            service_type=ServiceType.VPN_ACCOUNT.value,
            duration_days=30,
            requires_customer_credentials=False,
            auto_deliver_from_pool=True,
            fixed_price_irr=180000,
            current_price_irr=180000,
            stock_quantity=1,
            is_active=True,
        )
        db.add_all([spotify_prod, vpn_prod])
        await db.flush()

        vault_item = DigitalVaultItem(product_id=vpn_prod.id)
        vault_item.set_payload("vless://spotibuy-test-uuid@vpn.doodkade.com:443#Test")
        db.add(vault_item)

        family = SpotifyFamily(
            name=f"Family TR {uid}",
            master_email=f"master_{uid}@gmail.com",
            region="TR",
            max_members=5,
            status="ACTIVE",
        )
        family.set_master_password(f"fam_{uid}_{uuid.uuid4().hex[:6]}")
        db.add(family)

        card = BankCard(
            bank_name="سامان",
            cardholder_name="اسپاتی‌بای",
            card_number=f"6219{random.randint(10**11, 10**12 - 1)}",
            gateway_type="IRANIAN_CARD",
            is_active=True,
        )
        db.add(card)

        admin_res = await db.execute(select(AdminUser).limit(1))
        admin_obj = admin_res.scalar_one_or_none()
        if not admin_obj:
            admin_obj = AdminUser(
                username=f"spotibuy_admin_{uid}",
                password_hash="x",
                role=AdminRole.DEVELOPER,
                is_active=True,
            )
            db.add(admin_obj)
            await db.flush()

        await db.commit()
        spotify_id = spotify_prod.id
        vpn_id = vpn_prod.id
        family_id = family.id
        admin_id = admin_obj.id
        admin_user = admin_obj.username

    admin_cookie = create_access_token({"sub": admin_user, "role": "DEVELOPER"})

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # 1) Ordering Spotify upgrade WITHOUT credentials MUST fail (400)
        res_missing = await client.post(
            "/api/store/order",
            json={
                "customer_name": f"کاربر اسپاتیفای {uid}",
                "phone": "09123450001",
                "gateway_type": "IRANIAN_CARD",
                "items": [{"product_id": spotify_id, "quantity": 1}],
            },
        )
        assert res_missing.status_code == 400

        # 2) Ordering Spotify upgrade WITH credentials succeeds and encrypts password
        buyer_creds = f"buyer_{uid}_{uuid.uuid4().hex[:6]}"
        fixed_creds = f"fixed_{uid}_{uuid.uuid4().hex[:6]}"
        res_ok = await client.post(
            "/api/store/order",
            json={
                "customer_name": f"کاربر اسپاتیفای {uid}",
                "phone": "09123450001",
                "gateway_type": "IRANIAN_CARD",
                "service_account_email": f"buyer_{uid}@gmail.com",
                "service_account_password": buyer_creds,
                "service_account_mode": "EXISTING_ACCOUNT",
                "items": [{"product_id": spotify_id, "quantity": 1}],
            },
        )
        assert res_ok.status_code == 200
        spot_order_num = res_ok.json()["order_number"]

        # 3) Ordering VPN WITHOUT credentials succeeds (no Spotify credentials required)
        res_vpn = await client.post(
            "/api/store/order",
            json={
                "customer_name": "کاربر وی پی ان",
                "phone": "09123450002",
                "gateway_type": "IRANIAN_CARD",
                "items": [{"product_id": vpn_id, "quantity": 1}],
            },
        )
        assert res_vpn.status_code == 200
        vpn_order_num = res_vpn.json()["order_number"]

    # Check Fernet storage, NEED_ACTION update flow, Family assignment & Vault auto-delivery
    async with AsyncSessionLocal() as db:
        o_res = await db.execute(
            select(Order).where(Order.order_number == spot_order_num)
        )
        spot_order = o_res.scalar_one()
        assert "Test" in spot_order.service_account_email or spot_order.service_account_email == f"buyer_{uid}@gmail.com"
        assert spot_order.service_password_encrypted is not None
        assert buyer_creds not in spot_order.service_password_encrypted
        assert spot_order.decrypted_service_password == buyer_creds
        assert spot_order.shipping_cost_irr == 0

        # Phone search tracking must mask email and omit credentials
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            trk_phone = await client.get("/order-track?q=09123450001")
            assert trk_phone.status_code == 200
            assert f"buyer_{uid}@gmail.com" not in trk_phone.text

        # Flag NEED_ACTION -> customer updates via store API -> returns to APPROVED
        await flag_order_credential_issue(
            bot=None,
            session=db,
            order=spot_order,
            issue_reason="رمز عبور اشتباه است",
            admin_label="تست ادمین",
        )
        await db.commit()
        assert spot_order.status == OrderStatus.NEED_ACTION.value

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        res_fix = await client.post(
            f"/api/store/orders/{spot_order_num}/update-credentials",
            json={
                "phone": "09123450001",
                "service_account_email": f"buyer_fixed_{uid}@gmail.com",
                "service_account_password": fixed_creds,
                "service_account_mode": "EXISTING_ACCOUNT",
            },
        )
        assert res_fix.status_code == 200
        assert res_fix.json()["status"] == OrderStatus.APPROVED.value

        # Fulfill Spotify order with Family assignment via Admin API
        res_fulfill = await client.post(
            f"/admin/api/orders/{spot_order.id}/dispatch-tracking",
            cookies={"store_admin_session": admin_cookie},
            json={
                "new_status": "SHIPPED",
                "spotify_family_id": family_id,
                "activation_note": "به فمیلی اضافه شدید",
                "notify_customer": False,
            },
        )
        assert res_fulfill.status_code == 200
        assert res_fulfill.json()["subscriptions_count"] == 1

        # Filter /admin/users by family_id
        users_fam = await client.get(
            f"/admin/users?family_id={family_id}",
            cookies={"store_admin_session": admin_cookie},
        )
        assert users_fam.status_code == 200
        assert f"کاربر اسپاتیفای {uid}" in users_fam.text

        users_none = await client.get(
            "/admin/users?family_id=none",
            cookies={"store_admin_session": admin_cookie},
        )
        assert users_none.status_code == 200
        assert f"کاربر اسپاتیفای {uid}" not in users_none.text

        # Check Families admin page loads
        fam_page = await client.get(
            "/admin/families", cookies={"store_admin_session": admin_cookie}
        )
        assert fam_page.status_code == 200
        assert f"Family TR {uid}" in fam_page.text

    # Test auto-vault delivery for VPN order
    async with AsyncSessionLocal() as db:
        v_res = await db.execute(
            select(Order).where(Order.order_number == vpn_order_num)
        )
        vpn_order = v_res.scalar_one()
        vpn_order.status = OrderStatus.APPROVED.value
        await db.commit()

        auto_ok = await try_auto_fulfill_digital_order(None, db, vpn_order.id)
        await db.commit()
        assert auto_ok is True

        v_fresh = await db.get(Order, vpn_order.id)
        assert v_fresh.status == OrderStatus.SHIPPED.value
        assert "vless://spotibuy-test-uuid@vpn.doodkade.com:443#Test" in (
            v_fresh.decrypted_delivered_credentials or ""
        )

        # Test exact order tracking reveals delivered VPN config when SHIPPED
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            trk_exact = await client.get(f"/order-track?q={vpn_order_num}")
            assert trk_exact.status_code == 200
            assert (
                "vless://spotibuy-test-uuid@vpn.doodkade.com:443#Test" in trk_exact.text
            )

        # Test expiry maintenance marks past-due subscription EXPIRED
        expired_sub = Subscription(
            user_id=v_fresh.user_id,
            plan_title="Expired Test Sub",
            service_type=ServiceType.VPN_ACCOUNT.value,
            duration_days=30,
            started_at=datetime.now(timezone.utc).replace(tzinfo=None)
            - timedelta(days=31),
            expires_at=datetime.now(timezone.utc).replace(tzinfo=None)
            - timedelta(days=1),
            status=SubscriptionStatus.ACTIVE.value,
        )
        db.add(expired_sub)
        await db.commit()

        stats = await run_subscription_expiry_maintenance(None, db)
        await db.commit()
        assert stats["expired"] >= 1
        refreshed_sub = await db.get(Subscription, expired_sub.id)
        assert refreshed_sub.status == SubscriptionStatus.EXPIRED.value


def test_spotibuy_regions_restricted_to_turkey_only():
    asyncio.run(_run_regions_restricted_to_turkey_only())


async def _run_regions_restricted_to_turkey_only():
    from pathlib import Path
    from app.models.family import REGION_LABELS_FA

    await init_db()
    assert list(REGION_LABELS_FA.keys()) == ["TR"]

    for tpl in ("app/web/templates/webapp.html", "app/web/templates/store/checkout.html"):
        text = Path(tpl).read_text(encoding="utf-8")
        assert '<option value="TR" selected>' in text
        assert '<option value="IN">' not in text
        assert '<option value="UAE">' not in text
        assert '<option value="US">' not in text

    admin_cookie = create_access_token(
        {"sub": settings.WEB_ADMIN_USERNAME, "role": "DEVELOPER"}
    )
    uid = uuid.uuid4().hex[:6]
    fam_name = f"Family Force TR {uid}"
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        res_add = await client.post(
            "/admin/families/add",
            cookies={"store_admin_session": admin_cookie},
            data={
                "name": fam_name,
                "master_email": f"tr_{uid}@spotibuy.io",
                "region": "US",
                "max_members": "5",
            },
            follow_redirects=False,
        )
        assert res_add.status_code in (302, 303)

    async with AsyncSessionLocal() as db:
        fam = (
            await db.execute(
                select(SpotifyFamily).where(SpotifyFamily.name == fam_name)
            )
        ).scalar_one()
        assert fam.region == "TR"
        await db.delete(fam)
        await db.commit()
