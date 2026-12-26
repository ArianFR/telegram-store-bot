import logging
from datetime import datetime, timezone
from aiogram import Router, F
from aiogram.types import CallbackQuery
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.config import settings
from app.database import get_session_context
from app.models.order import Order, OrderStatus
from app.models.user import User, CustomerType
from app.services.inventory import deduct_order_inventory, restore_order_inventory
from app.services.reporting import (
    update_receipt_status_in_group,
    send_low_stock_alert,
    send_active_order_card,
    update_active_order_shipped,
)
from app.services.order_followup import send_order_followup_to_customer
from app.services.gamification import (
    award_loyalty_points,
    refund_order_wallet_if_needed,
)
from app.services.fulfillment_service import (
    try_auto_fulfill_digital_order,
    fulfill_order_and_activate_subscription,
    flag_order_credential_issue,
)

logger = logging.getLogger("store_bot.approval")
router = Router(name="group_approval_router")


def is_authorized_admin(user_id: int) -> bool:
    return user_id in settings.admin_ids


@router.callback_query(F.data.startswith("approve_rcpt:"))
async def cb_approve_receipt(query: CallbackQuery):
    """Admin approves payment receipt"""
    # Check admin privilege (if private or in group)
    if settings.admin_ids and query.from_user.id not in settings.admin_ids:
        # Check if chat is the supergroup and user is chat administrator
        try:
            member = await query.bot.get_chat_member(
                query.message.chat.id, query.from_user.id
            )
            if member.status not in ["creator", "administrator"]:
                await query.answer(
                    "⛔️ شما مجاز به تایید این فیش نیستید.", show_alert=True
                )
                return
        except Exception:
            await query.answer("⛔️ شما مجاز به تایید این فیش نیستید.", show_alert=True)
            return

    order_id = int(query.data.split(":")[1])
    admin_name = query.from_user.full_name or f"@{query.from_user.username}"

    async with get_session_context() as session:
        result = await session.execute(
            select(Order)
            .options(selectinload(Order.user), selectinload(Order.bank_card))
            .where(Order.id == order_id)
        )
        order = result.scalar_one_or_none()

        if not order:
            await query.answer("سفارش مورد نظر یافت نشد!", show_alert=True)
            return

        if order.status == OrderStatus.APPROVED.value:
            await query.answer("این سفارش قبلاً تایید شده است.", show_alert=True)
            return

        order.status = OrderStatus.APPROVED.value
        order.approved_by = admin_name
        order.approved_at = datetime.now(timezone.utc).replace(tzinfo=None)
        await session.commit()

        # Award loyalty points
        await award_loyalty_points(session, order.id)

        # Referral reward in points is automatically processed inside award_loyalty_points
        # allowing referrers/visitors to earn loyalty points and convert them to cash balance anytime.

        # Bi-directional sync with WooCommerce
        try:
            from app.services.woocommerce import update_wc_order_status

            await update_wc_order_status(session, order.id, "APPROVED")
        except Exception:
            pass

        # Deduct inventory & check low stock
        low_stock_prods = await deduct_order_inventory(session, order.id)

        # Attempt instant digital auto-delivery from vault (e.g. VPN / Premade)
        auto_fulfilled = False
        try:
            auto_fulfilled = await try_auto_fulfill_digital_order(
                query.bot, session, order.id
            )
        except Exception as e:
            logger.warning(f"Auto-vault delivery failed on receipt approval: {e}")

        # Update topic message in Supergroup
        await update_receipt_status_in_group(
            bot=query.bot,
            session=session,
            order=order,
            new_status=OrderStatus.SHIPPED if auto_fulfilled else OrderStatus.APPROVED,
            admin_name=admin_name,
        )

        # Send to Active Orders topic for activation if not auto-delivered
        if not auto_fulfilled:
            await send_active_order_card(query.bot, session, order.id)

        # Trigger inventory alerts if needed
        for prod in low_stock_prods:
            await send_low_stock_alert(query.bot, session, prod)

        # Notify customer in private chat if auto-vault didn't already send delivery payload
        if not auto_fulfilled:
            try:
                await send_order_followup_to_customer(
                    bot=query.bot,
                    session=session,
                    order_id=order.id,
                    new_status=OrderStatus.APPROVED.value,
                )
            except Exception as e:
                logger.warning(f"Failed to notify customer about order approval: {e}")

    await query.answer(
        "✅ فیش تایید و اشتراک به صورت خودکار تحویل شد!"
        if auto_fulfilled
        else "✅ فیش واریزی تایید و سفارش به صف فعالسازی ارسال شد."
    )

    # If the callback came from a message with inline keyboard in private chat, edit it
    if query.message.chat.type == "private":
        await query.message.edit_reply_markup(reply_markup=None)
        await query.message.answer(f"✅ سفارش {order.order_number} تایید شد.")


@router.callback_query(F.data.startswith("reject_rcpt:"))
async def cb_reject_receipt(query: CallbackQuery):
    """Admin rejects payment receipt"""
    if settings.admin_ids and query.from_user.id not in settings.admin_ids:
        try:
            member = await query.bot.get_chat_member(
                query.message.chat.id, query.from_user.id
            )
            if member.status not in ["creator", "administrator"]:
                await query.answer("⛔️ شما مجاز به رد این فیش نیستید.", show_alert=True)
                return
        except Exception:
            await query.answer("⛔️ شما مجاز به رد این فیش نیستید.", show_alert=True)
            return

    order_id = int(query.data.split(":")[1])
    admin_name = query.from_user.full_name or f"@{query.from_user.username}"

    async with get_session_context() as session:
        result = await session.execute(
            select(Order)
            .options(selectinload(Order.user), selectinload(Order.bank_card))
            .where(Order.id == order_id)
        )
        order = result.scalar_one_or_none()

        if not order:
            await query.answer("سفارش یافت نشد!", show_alert=True)
            return

        order.status = OrderStatus.REJECTED.value
        order.approved_by = admin_name
        order.reject_reason = "فیش نامعتبر یا عدم احراز واریز"
        await refund_order_wallet_if_needed(session, order, reason=order.reject_reason)
        await restore_order_inventory(session, order.id)
        await session.commit()

        # Bi-directional sync with WooCommerce
        try:
            from app.services.woocommerce import update_wc_order_status

            await update_wc_order_status(session, order.id, "REJECTED")
        except Exception:
            pass

        # Update topic message in Supergroup
        await update_receipt_status_in_group(
            bot=query.bot,
            session=session,
            order=order,
            new_status=OrderStatus.REJECTED,
            admin_name=admin_name,
            reason=order.reject_reason,
        )

        # Notify customer
        try:
            await send_order_followup_to_customer(
                bot=query.bot,
                session=session,
                order_id=order.id,
                new_status=OrderStatus.REJECTED.value,
                extra_data={"reason": order.reject_reason},
            )
        except Exception as e:
            logger.warning(f"Failed to notify customer about order rejection: {e}")

    await query.answer("❌ فیش واریزی رد شد و به مشتری اطلاع داده شد.")

    if query.message.chat.type == "private":
        await query.message.edit_reply_markup(reply_markup=None)
        await query.message.answer(f"❌ سفارش {order.order_number} رد شد.")


@router.callback_query(F.data.startswith("mark_shipped:"))
async def cb_mark_shipped_by_member(query: CallbackQuery):
    """
    Any group member can click the button after shipping the order.
    Marks the order as SHIPPED, records member's name, edits topic card,
    and notifies customer in private chat.
    """
    order_id = int(query.data.split(":")[1])
    member_name = query.from_user.full_name or f"@{query.from_user.username}"

    async with get_session_context() as session:
        result = await session.execute(
            select(Order)
            .options(selectinload(Order.user), selectinload(Order.items))
            .where(Order.id == order_id)
        )
        order = result.scalar_one_or_none()

        if not order:
            await query.answer("سفارش یافت نشد!", show_alert=True)
            return

        if order.status == OrderStatus.SHIPPED.value:
            await query.answer(
                "این سفارش قبلاً به عنوان ارسال شده ثبت گردیده است.", show_alert=True
            )
            return

        # Activate digital subscription & mark order as SHIPPED
        await fulfill_order_and_activate_subscription(
            session=session,
            order=order,
            admin_label=member_name,
        )
        await session.commit()

        # Bi-directional sync with WooCommerce
        try:
            from app.services.woocommerce import update_wc_order_status

            await update_wc_order_status(session, order.id, "SHIPPED")
        except Exception:
            pass

        # Update Active Orders topic card
        await update_active_order_shipped(
            bot=query.bot, session=session, order=order, shipped_by_name=member_name
        )

        # Notify Customer
        try:
            await send_order_followup_to_customer(
                bot=query.bot,
                session=session,
                order_id=order.id,
                new_status=OrderStatus.SHIPPED.value,
            )
        except Exception as e:
            logger.warning(f"Failed to notify customer about activation: {e}")

    await query.answer("✅ ثبت شد! اشتراک فعال و به مشتری اطلاع‌رسانی گردید.")


@router.callback_query(F.data.startswith("cred_issue:"))
async def cb_flag_credential_issue(query: CallbackQuery):
    """Admin/member in Supergroup flags Spotify credential error and prompts customer to fix."""
    if settings.admin_ids and query.from_user.id not in settings.admin_ids:
        try:
            member = await query.bot.get_chat_member(
                query.message.chat.id, query.from_user.id
            )
            if member.status not in ["creator", "administrator"]:
                await query.answer("⛔️ دسترسی مجاز نیست.", show_alert=True)
                return
        except Exception:
            await query.answer("⛔️ دسترسی مجاز نیست.", show_alert=True)
            return

    order_id = int(query.data.split(":")[1])
    admin_name = query.from_user.full_name or f"@{query.from_user.username}"
    issue_msg = "ایمیل یا رمز عبور اکانت اسپاتیفای نیاز به اصلاح دارد (یا اکانت با گوگل ساخته شده و محدودیت فمیلی دارد)."

    async with get_session_context() as session:
        result = await session.execute(
            select(Order).options(selectinload(Order.user)).where(Order.id == order_id)
        )
        order = result.scalar_one_or_none()
        if not order:
            await query.answer("سفارش یافت نشد!", show_alert=True)
            return

        sent = await flag_order_credential_issue(
            bot=query.bot,
            session=session,
            order=order,
            issue_reason=issue_msg,
            admin_label=admin_name,
        )

    await query.answer(
        "⚠️ وضعیت سفارش به «نیازمند اصلاح اطلاعات» تغییر یافت و به مشتری پیام داده شد."
        if sent
        else "⚠️ وضعیت سفارش به «نیازمند اصلاح اطلاعات» تغییر یافت.",
        show_alert=True,
    )


@router.callback_query(F.data.startswith("adm_user_role:"))
async def cb_adm_user_role(query: CallbackQuery):
    """Toggle customer type between RETAIL and WHOLESALE from supergroup topic"""
    user_id = int(query.data.split(":")[1])
    async with get_session_context() as session:
        user = await session.get(User, user_id)
        if not user:
            await query.answer("کاربر یافت نشد!", show_alert=True)
            return

        # Cycle between RETAIL -> WHOLESALE -> VISITOR -> RETAIL
        if user.customer_type == CustomerType.RETAIL.value:
            new_role = CustomerType.WHOLESALE.value
            role_name = "عمده‌فروش / همکار"
            role_msg = "از این پس قیمت‌های عمده‌فروشی برای شما در ربات و مینی‌اپ اعمال خواهد شد. ✨"
        elif user.customer_type == CustomerType.WHOLESALE.value:
            new_role = CustomerType.VISITOR.value
            role_name = "ویزیتور / بازاریاب"
            role_msg = "از این پس قیمت‌های ویژه ویزیتوری برای شما اعمال می‌شود و از خریدهای تمام زیرمجموعه‌های خود امتیاز نقدی دریافت می‌کنید. ✨"
        else:
            new_role = CustomerType.RETAIL.value
            role_name = "مشتری عادی"
            role_msg = "سطح کاربری شما به مشتری عادی تغییر یافت."

        user.customer_type = new_role
        await session.commit()

        await query.answer(f"سطح کاربر به «{role_name}» تغییر یافت.", show_alert=True)

        if user.telegram_id:
            try:
                notify_txt = (
                    f"🔔 <b>بروزرسانی سطح حساب کاربری</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━\n"
                    f"کاربر گرامی، سطح حساب شما توسط مدیریت فروشگاه به <b>«{role_name}»</b> تغییر یافت.\n"
                    f"{role_msg}"
                )
                await query.bot.send_message(
                    chat_id=user.telegram_id, text=notify_txt, parse_mode="HTML"
                )
            except Exception:
                pass


@router.callback_query(F.data.startswith("adm_user_wallet:"))
async def cb_adm_user_wallet(query: CallbackQuery):
    """Charge user wallet from supergroup topic"""
    user_id = int(query.data.split(":")[1])
    async with get_session_context() as session:
        user = await session.get(User, user_id)
        if not user:
            await query.answer("کاربر یافت نشد!", show_alert=True)
            return

        charge_amount = 200000
        user.wallet_balance_irr = (user.wallet_balance_irr or 0) + charge_amount
        from app.models.wallet import WalletTransaction, WalletTransactionType

        tx = WalletTransaction(
            user_id=user.id,
            amount_irr=charge_amount,
            balance_after_irr=user.wallet_balance_irr,
            tx_type=WalletTransactionType.DEPOSIT.value,
            description=f"شارژ هدیه توسط مدیریت در تاپیک اعضا ({query.from_user.full_name})",
        )
        session.add(tx)
        await session.commit()

        await query.answer(
            f"مبلغ {charge_amount:,.0f} تومان به کیف پول افزوده شد.\nموجودی جدید: {user.wallet_balance_irr:,.0f} تومان",
            show_alert=True,
        )

        if user.telegram_id:
            try:
                await query.bot.send_message(
                    chat_id=user.telegram_id,
                    text=f"🎁 <b>شارژ هدیه از سوی مدیریت فروشگاه!</b>\n\nمبلغ <b>{charge_amount:,.0f} تومان</b> به کیف پول شما اضافه شد.\n💳 موجودی فعلی: <b>{user.wallet_balance_irr:,.0f} تومان</b>",
                    parse_mode="HTML",
                )
            except Exception:
                pass


@router.callback_query(F.data.startswith("adm_user_toggle:"))
async def cb_adm_user_toggle(query: CallbackQuery):
    """Block / Unblock user from supergroup topic"""
    user_id = int(query.data.split(":")[1])
    async with get_session_context() as session:
        user = await session.get(User, user_id)
        if not user:
            await query.answer("کاربر یافت نشد!", show_alert=True)
            return

        user.is_blocked = not user.is_blocked
        await session.commit()
        status_txt = "مسدود شد 🚫" if user.is_blocked else "فعال شد 🟢"
        await query.answer(f"وضعیت کاربر: {status_txt}", show_alert=True)


@router.callback_query(F.data.startswith("adm_user_info:"))
async def cb_adm_user_info(query: CallbackQuery):
    """Show details of user from supergroup topic"""
    user_id = int(query.data.split(":")[1])
    async with get_session_context() as session:
        user = await session.get(User, user_id)
        if not user:
            await query.answer("کاربر یافت نشد!", show_alert=True)
            return

        from sqlalchemy import func

        orders_res = await session.execute(
            select(
                func.count(Order.id), func.coalesce(func.sum(Order.total_amount_irr), 0)
            ).where(
                Order.user_id == user.id, Order.status == OrderStatus.APPROVED.value
            )
        )
        order_count, total_spent = orders_res.one()

        info = (
            f"👤 کاربر #{user.id}\n"
            f"نام: {user.full_name}\n"
            f"شماره: {user.phone_number or 'ثبت نشده'}\n"
            f"کیف پول: {user.wallet_balance_irr:,.0f} تومان\n"
            f"سفارشات موفق: {order_count} عدد\n"
            f"مجموع خرید: {int(total_spent):,.0f} تومان\n"
            f"نوع حساب: {'عمده‌فروش' if user.customer_type == 'WHOLESALE' else 'عادی'}"
        )
        await query.answer(info, show_alert=True)
