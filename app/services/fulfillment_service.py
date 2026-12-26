import html
import logging
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple
import jdatetime
from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.models.order import Order, OrderItem, OrderStatus
from app.models.product import Product, ProductVariation
from app.models.family import SpotifyFamily
from app.models.subscription import (
    Subscription,
    SubscriptionStatus,
    ServiceType,
    DigitalVaultItem,
)
from app.models.user import User

logger = logging.getLogger("store_bot.fulfillment")


def resolve_item_duration_days(
    product: Optional[Product], variation: Optional[ProductVariation] = None
) -> int:
    if variation and getattr(variation, "duration_days", None):
        return max(1, int(variation.duration_days))
    if product and getattr(product, "duration_days", None):
        return max(1, int(product.duration_days))
    return 30


async def cart_requires_spotify_credentials(
    session: AsyncSession, cart_items: List[Tuple[int, int, Optional[int]]]
) -> bool:
    """Returns True if any product in cart requires customer Spotify account credentials."""
    for prod_id, _, _ in cart_items:
        prod = await session.get(Product, prod_id)
        if prod and prod.effective_requires_credentials:
            return True
    return False


async def sync_product_pool_stock(session: AsyncSession, product_id: int) -> int:
    """Synchronizes product stock_quantity with unused DigitalVaultItem count if pool has items."""
    unused_res = await session.execute(
        select(func.count(DigitalVaultItem.id)).where(
            DigitalVaultItem.product_id == product_id,
            DigitalVaultItem.is_used.is_(False),
        )
    )
    unused_count = unused_res.scalar() or 0
    total_res = await session.execute(
        select(func.count(DigitalVaultItem.id)).where(
            DigitalVaultItem.product_id == product_id
        )
    )
    total_count = total_res.scalar() or 0
    prod = await session.get(Product, product_id)
    if prod and total_count > 0 and prod.auto_deliver_from_pool:
        prod.stock_quantity = unused_count
    return unused_count


async def create_or_extend_subscriptions_for_order(
    session: AsyncSession,
    order: Order,
    spotify_family_id: Optional[int] = None,
    delivered_credentials: Optional[str] = None,
    activation_note: Optional[str] = None,
    custom_duration_days: Optional[int] = None,
) -> List[Subscription]:
    """
    Creates or extends Subscription records for all items in an order.
    If the customer already has an active non-expired subscription for the same
    service_type and target_account_email, extends from the existing expires_at.
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    created_subs: List[Subscription] = []
    max_expiry: Optional[datetime] = None

    # Ensure items are loaded
    items_res = await session.execute(
        select(OrderItem)
        .options(selectinload(OrderItem.product), selectinload(OrderItem.variation))
        .where(OrderItem.order_id == order.id)
    )
    order_items = items_res.scalars().all()

    # Avoid creating duplicate subscriptions for the same order_id
    existing_order_subs_res = await session.execute(
        select(Subscription).where(Subscription.order_id == order.id)
    )
    existing_order_subs = existing_order_subs_res.scalars().all()
    if existing_order_subs:
        for sub in existing_order_subs:
            if spotify_family_id is not None:
                sub.spotify_family_id = spotify_family_id
            if delivered_credentials:
                sub.set_delivered_payload(delivered_credentials)
            if activation_note:
                sub.activation_note = activation_note
            if custom_duration_days and custom_duration_days > 0:
                sub.duration_days = custom_duration_days
                sub.expires_at = sub.started_at + timedelta(days=custom_duration_days)
            if max_expiry is None or sub.expires_at > max_expiry:
                max_expiry = sub.expires_at
        if max_expiry:
            order.subscription_expires_at = max_expiry
        return list(existing_order_subs)

    for oi in order_items:
        prod = oi.product or (
            await session.get(Product, oi.product_id) if oi.product_id else None
        )
        var = oi.variation or (
            await session.get(ProductVariation, oi.variation_id)
            if oi.variation_id
            else None
        )
        s_type = (
            prod.service_type
            if prod and prod.service_type
            else ServiceType.SPOTIFY_UPGRADE.value
        )
        per_unit_days = custom_duration_days or resolve_item_duration_days(prod, var)
        total_days = max(1, per_unit_days * max(1, oi.quantity or 1))
        target_email = (order.service_account_email or "").strip() or None

        # Check if user has an active subscription on the same target email & service_type to extend
        existing_active = None
        if target_email and s_type == ServiceType.SPOTIFY_UPGRADE.value:
            active_res = await session.execute(
                select(Subscription)
                .where(
                    Subscription.user_id == order.user_id,
                    Subscription.service_type == s_type,
                    Subscription.target_account_email == target_email,
                    Subscription.status == SubscriptionStatus.ACTIVE.value,
                    Subscription.expires_at > now,
                )
                .order_by(Subscription.expires_at.desc())
            )
            existing_active = active_res.scalars().first()

        if existing_active:
            existing_active.expires_at = existing_active.expires_at + timedelta(
                days=total_days
            )
            existing_active.duration_days = (
                existing_active.duration_days or 0
            ) + total_days
            existing_active.order_id = order.id
            existing_active.reminded_3d = False
            existing_active.reminded_1d = False
            existing_active.expired_notified = False
            if spotify_family_id is not None:
                existing_active.spotify_family_id = spotify_family_id
            if activation_note:
                existing_active.activation_note = activation_note
            if delivered_credentials:
                existing_active.set_delivered_payload(delivered_credentials)
            created_subs.append(existing_active)
            sub_exp = existing_active.expires_at
        else:
            sub_exp = now + timedelta(days=total_days)
            new_sub = Subscription(
                user_id=order.user_id,
                order_id=order.id,
                product_id=oi.product_id,
                variation_id=oi.variation_id,
                spotify_family_id=spotify_family_id
                if s_type == ServiceType.SPOTIFY_UPGRADE.value
                else None,
                service_type=s_type,
                plan_title=oi.display_name,
                target_account_email=target_email,
                activation_note=activation_note,
                duration_days=total_days,
                started_at=now,
                expires_at=sub_exp,
                status=SubscriptionStatus.ACTIVE.value,
            )
            if delivered_credentials:
                new_sub.set_delivered_payload(delivered_credentials)
            session.add(new_sub)
            created_subs.append(new_sub)

        if max_expiry is None or sub_exp > max_expiry:
            max_expiry = sub_exp

    if max_expiry:
        order.subscription_expires_at = max_expiry

    return created_subs


async def fulfill_order_and_activate_subscription(
    session: AsyncSession,
    order: Order,
    admin_label: str,
    spotify_family_id: Optional[int] = None,
    delivered_credentials: Optional[str] = None,
    activation_note: Optional[str] = None,
    custom_duration_days: Optional[int] = None,
    force_overfill_family: bool = False,
) -> Tuple[bool, str, List[Subscription]]:
    """
    Completes digital order fulfillment:
    - Validates and assigns SpotifyFamily to both Order and User (if provided)
    - Saves customer's Spotify email to User profile
    - Encrypts delivered credentials / VPN config onto Order
    - Marks Order as SHIPPED (فعال و تحویل داده شد)
    - Creates or extends Subscription records
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    user = await session.get(User, order.user_id) if order.user_id else None

    if spotify_family_id is not None:
        if spotify_family_id == 0:
            order.spotify_family_id = None
        else:
            fam_res = await session.execute(
                select(SpotifyFamily)
                .options(selectinload(SpotifyFamily.members))
                .where(SpotifyFamily.id == spotify_family_id)
            )
            family = fam_res.scalar_one_or_none()
            if not family:
                return False, "فمیلی انتخاب‌شده یافت نشد.", []

            already_in_family = any(
                m.id == order.user_id for m in (family.members or [])
            )
            if (
                not already_in_family
                and family.free_slots <= 0
                and not force_overfill_family
            ):
                return (
                    False,
                    f"ظرفیت «{family.name}» تکمیل است ({family.members_count}/{family.max_members}). لطفاً فمیلی دیگری انتخاب کنید.",
                    [],
                )

            order.spotify_family_id = family.id
            if user:
                user.spotify_family_id = family.id

    if user and order.service_account_email:
        user.spotify_email = order.service_account_email.strip()

    if delivered_credentials is not None and delivered_credentials.strip():
        order.set_delivered_credentials(delivered_credentials.strip())

    if activation_note is not None:
        order.shipping_note = activation_note.strip() or None

    order.credential_issue_note = None
    order.delivery_type = "DIGITAL"
    order.status = OrderStatus.SHIPPED.value
    order.shipped_by = admin_label
    if not order.shipped_at:
        order.shipped_at = now

    subs = await create_or_extend_subscriptions_for_order(
        session=session,
        order=order,
        spotify_family_id=order.spotify_family_id,
        delivered_credentials=delivered_credentials,
        activation_note=activation_note,
        custom_duration_days=custom_duration_days,
    )
    await session.flush()
    return True, "اشتراک با موفقیت فعال و ثبت گردید.", subs


async def try_auto_fulfill_digital_order(
    bot: Optional[Bot], session: AsyncSession, order_id: int
) -> bool:
    """
    Attempts zero-touch auto-delivery from DigitalVaultItem pool after payment approval.
    Strictly runs ONLY when all items in the order have auto_deliver_from_pool=True
    and do NOT require customer credentials (e.g., VPN accounts or premade accounts).
    """
    res = await session.execute(
        select(Order)
        .options(
            selectinload(Order.items).selectinload(OrderItem.product),
            selectinload(Order.user),
        )
        .where(Order.id == order_id)
    )
    order = res.scalar_one_or_none()
    if not order or not order.items:
        return False

    if order.status == OrderStatus.SHIPPED.value:
        return False

    # Verify every item supports pool auto-delivery and enough unused keys exist
    needed_by_product = []
    for oi in order.items:
        prod = oi.product or (
            await session.get(Product, oi.product_id) if oi.product_id else None
        )
        if (
            not prod
            or not prod.auto_deliver_from_pool
            or prod.effective_requires_credentials
        ):
            return False

        q = (
            select(DigitalVaultItem)
            .where(
                DigitalVaultItem.product_id == prod.id,
                DigitalVaultItem.is_used.is_(False),
            )
            .order_by(DigitalVaultItem.id.asc())
            .limit(max(1, oi.quantity))
        )
        v_res = await session.execute(q)
        keys = v_res.scalars().all()
        if len(keys) < max(1, oi.quantity):
            return False
        needed_by_product.append((oi, prod, keys))

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    delivered_blocks: List[str] = []
    touched_product_ids = set()

    for oi, prod, keys in needed_by_product:
        for idx, key_item in enumerate(keys, 1):
            key_item.is_used = True
            key_item.assigned_order_id = order.id
            key_item.assigned_user_id = order.user_id
            key_item.used_at = now
            secret_txt = key_item.decrypted_payload
            label_prefix = f"[{oi.display_name}" + (
                f" #{idx}]" if len(keys) > 1 else "]"
            )
            delivered_blocks.append(f"{label_prefix}\n{secret_txt}")
        touched_product_ids.add(prod.id)

    combined_payload = "\n\n".join(delivered_blocks)
    ok, _, _ = await fulfill_order_and_activate_subscription(
        session=session,
        order=order,
        admin_label="تحویل آنی هوشمند (Auto-Vault)",
        delivered_credentials=combined_payload,
        activation_note="تحویل خودکار بلافاصله پس از تایید پرداخت از مخزن دیجیتال",
    )
    if not ok:
        return False

    for pid in touched_product_ids:
        await sync_product_pool_stock(session, pid)

    await session.commit()

    if bot:
        try:
            from app.services.order_followup import send_order_followup_to_customer

            await send_order_followup_to_customer(
                bot=bot,
                session=session,
                order_id=order.id,
                new_status=OrderStatus.SHIPPED.value,
            )
        except Exception as exc:
            logger.warning(
                f"Auto-vault customer notification failed for order {order.id}: {exc}"
            )

    return True


async def flag_order_credential_issue(
    bot: Optional[Bot],
    session: AsyncSession,
    order: Order,
    issue_reason: str,
    admin_label: str,
) -> bool:
    """Marks order as NEED_ACTION and sends interactive Telegram prompt for customer to fix Spotify login."""
    clean_reason = (
        issue_reason.strip()
        or "ایمیل یا رمز عبور اکانت اسپاتیفای نیاز به بررسی و اصلاح دارد."
    )
    order.status = OrderStatus.NEED_ACTION.value
    order.credential_issue_note = clean_reason
    order.admin_notes = f"[{admin_label}] نیاز به اصلاح اطلاعات اکانت: {clean_reason}"
    await session.commit()

    if not bot or not order.user_id:
        return False

    user = await session.get(User, order.user_id)
    if not user or not user.telegram_id or user.telegram_id <= 0:
        return False

    is_https = settings.WEBAPP_URL.strip().startswith("https://")
    web_url = f"{settings.clean_webapp_url}?tab=orders"
    btn = (
        InlineKeyboardButton(
            text="✏️ ویرایش اطلاعات اکانت اسپاتیفای در مینی‌اپ",
            web_app=WebAppInfo(url=web_url),
        )
        if is_https
        else InlineKeyboardButton(
            text="✏️ ویرایش اطلاعات اکانت اسپاتیفای",
            url=web_url,
        )
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[btn]])

    msg = (
        f"⚠️ <b>نیاز به اصلاح اطلاعات اکانت سفارش <code>{order.order_number}</code></b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"کارشناس فعالسازی هنگام ارتقای اکانت اسپاتیفای شما با مورد زیر مواجه شد:\n\n"
        f"🔸 <b>علت:</b> {html.escape(clean_reason)}\n\n"
        f"📧 <b>ایمیل ثبت‌شده فعلی:</b> <code>{html.escape(order.service_account_email or 'ثبت نشده')}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👇 لطفاً از طریق دکمه زیر وارد بخش سفارش‌های من در مینی‌اپ شوید و ایمیل یا رمز صحیح اکانت خود را ثبت نمایید تا بلافاصله فعالسازی انجام شود:"
    )
    try:
        await bot.send_message(
            chat_id=user.telegram_id,
            text=msg,
            parse_mode="HTML",
            reply_markup=kb,
        )
        return True
    except Exception as exc:
        logger.warning(
            f"Failed to send credential issue alert to user {user.id}: {exc}"
        )
        return False


async def run_subscription_expiry_maintenance(
    bot: Optional[Bot], session: AsyncSession
) -> dict:
    """
    Periodic maintenance job:
    1. Sends 3-day and 1-day renewal reminders to active subscribers on Telegram.
    2. Transitions overdue subscriptions to EXPIRED and notifies customers.
    3. Reports expired Family-slot members & expiring master SpotifyFamily accounts to Supergroup.
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    in_3d = now + timedelta(days=3)
    in_1d = now + timedelta(days=1)

    res = await session.execute(
        select(Subscription)
        .options(
            selectinload(Subscription.user), selectinload(Subscription.spotify_family)
        )
        .where(Subscription.status == SubscriptionStatus.ACTIVE.value)
    )
    active_subs = res.scalars().all()

    reminded_count = 0
    expired_count = 0
    expired_family_members: List[Subscription] = []

    is_https = settings.WEBAPP_URL.strip().startswith("https://")
    renew_btn = (
        InlineKeyboardButton(
            text="🔄 تمدید سریع اشتراک در مینی‌اپ",
            web_app=WebAppInfo(url=settings.clean_webapp_url),
        )
        if is_https
        else InlineKeyboardButton(
            text="🔄 تمدید سریع اشتراک",
            url=settings.clean_webapp_url,
        )
    )
    renew_kb = InlineKeyboardMarkup(inline_keyboard=[[renew_btn]])

    for sub in active_subs:
        if not sub.expires_at:
            continue

        # 1. Newly expired
        if sub.expires_at <= now:
            sub.status = SubscriptionStatus.EXPIRED.value
            expired_count += 1
            if sub.spotify_family_id:
                expired_family_members.append(sub)

            if (
                not sub.expired_notified
                and bot
                and sub.user
                and sub.user.telegram_id
                and sub.user.telegram_id > 0
            ):
                sub.expired_notified = True
                acc_line = (
                    f"\n📧 اکانت: <code>{html.escape(sub.target_account_email)}</code>"
                    if sub.target_account_email
                    else ""
                )
                try:
                    await bot.send_message(
                        chat_id=sub.user.telegram_id,
                        text=(
                            f"🔔 <b>پایان مهلت اشتراک شما</b>\n"
                            f"━━━━━━━━━━━━━━━━━━━━\n"
                            f"📦 سرویس: <b>{html.escape(sub.plan_title)}</b>{acc_line}\n\n"
                            f"مهلت اشتراک شما به پایان رسیده است. برای جلوگیری از قطع سرویس یا خروج از فمیلی اسپاتیفای، هم‌اکنون می‌توانید اشتراک خود را تمدید نمایید:"
                        ),
                        parse_mode="HTML",
                        reply_markup=renew_kb,
                    )
                except Exception:
                    pass
            continue

        # 2. 24-hour reminder
        if sub.expires_at <= in_1d and not sub.reminded_1d:
            sub.reminded_1d = True
            sub.reminded_3d = True
            reminded_count += 1
            if bot and sub.user and sub.user.telegram_id and sub.user.telegram_id > 0:
                j_exp = jdatetime.datetime.fromgregorian(
                    datetime=sub.expires_at
                ).strftime("%Y/%m/%d")
                try:
                    await bot.send_message(
                        chat_id=sub.user.telegram_id,
                        text=(
                            f"⏳ <b>کمتر از ۲۴ ساعت تا پایان اشتراک شما باقی مانده است!</b>\n"
                            f"━━━━━━━━━━━━━━━━━━━━\n"
                            f"📦 سرویس: <b>{html.escape(sub.plan_title)}</b>\n"
                            f"🗓 تاریخ انقضا: <b>{j_exp}</b>\n\n"
                            f"در صورت تمدید پیش از انقضا، مدت جدید بدون هیچ قطعی به انتهای اشتراک فعلی شما اضافه می‌شود."
                        ),
                        parse_mode="HTML",
                        reply_markup=renew_kb,
                    )
                except Exception:
                    pass

        # 3. 3-day reminder
        elif sub.expires_at <= in_3d and not sub.reminded_3d:
            sub.reminded_3d = True
            reminded_count += 1
            if bot and sub.user and sub.user.telegram_id and sub.user.telegram_id > 0:
                j_exp = jdatetime.datetime.fromgregorian(
                    datetime=sub.expires_at
                ).strftime("%Y/%m/%d")
                try:
                    await bot.send_message(
                        chat_id=sub.user.telegram_id,
                        text=(
                            f"🔔 <b>یادآوری تمدید اشتراک ({sub.remaining_days} روز باقی‌مانده)</b>\n"
                            f"━━━━━━━━━━━━━━━━━━━━\n"
                            f"📦 سرویس: <b>{html.escape(sub.plan_title)}</b>\n"
                            f"🗓 سررسید: <b>{j_exp}</b>\n\n"
                            f"جهت حفظ بدون وقفه پرمیوم اکانت یا کانفیگ خود، می‌توانید از دکمه زیر تمدید فرمایید:"
                        ),
                        parse_mode="HTML",
                        reply_markup=renew_kb,
                    )
                except Exception:
                    pass

    await session.commit()

    # Alert Supergroup if any Family slot member expired
    if bot and expired_family_members:
        try:
            from app.services.reporting import (
                get_supergroup_config,
                send_supergroup_message_resilient,
            )

            conf = await get_supergroup_config(session)
            sg_id = conf.get("supergroup_id")
            topic_id = conf.get("topic_inventory_id") or conf.get(
                "topic_active_orders_id"
            )
            if sg_id:
                lines = [
                    "⚠️ <b>هشدار انقضای اشتراک اعضای فمیلی اسپاتیفای</b>",
                    "━━━━━━━━━━━━━━━━━━━━",
                    "اشتراک کاربران زیر به پایان رسیده است؛ در صورت عدم تمدید، اسلات فمیلی آن‌ها را آزاد نمایید:\n",
                ]
                for s in expired_family_members[:15]:
                    fam_name = (
                        s.spotify_family.name
                        if s.spotify_family
                        else f"Family #{s.spotify_family_id}"
                    )
                    u_name = (s.user.full_name if s.user else "کاربر") or "کاربر"
                    lines.append(
                        f"• <b>{html.escape(u_name)}</b> | ایمیل: <code>{html.escape(s.target_account_email or '-')}</code> | فمیلی: <b>{html.escape(fam_name)}</b>"
                    )
                await send_supergroup_message_resilient(
                    bot=bot,
                    chat_id=sg_id,
                    text="\n".join(lines),
                    topic_id=topic_id,
                    parse_mode="HTML",
                )
        except Exception as exc:
            logger.warning(
                f"Failed sending supergroup expired family slot alert: {exc}"
            )

    return {"reminded": reminded_count, "expired": expired_count}
