import html
import logging
from typing import Optional, Tuple
import jdatetime
from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.models.order import Order, OrderStatus

logger = logging.getLogger(__name__)


def format_order_followup_message(
    order: Order, status_val: str, extra_data: Optional[dict] = None
) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """
    Constructs an informative, polite, Persian HTML message and inline keyboard
    for customer digital subscription lifecycle notifications (Spotify & VPN).
    """
    extra = extra_data or {}
    status_str = status_val.upper() if isinstance(status_val, str) else str(status_val)

    items_list = []
    if order.items:
        for it in order.items:
            var_txt = f" ({it.variation_title})" if it.variation_title else ""
            items_list.append(
                f"▫️ {html.escape(it.product_title)}{html.escape(var_txt)} (×{it.quantity})"
            )
    items_summary = "\n".join(items_list) if items_list else "سرویس‌های ثبت‌شده در سفارش"

    total_price = f"{order.total_amount_irr:,.0f} تومان"
    if order.currency and order.currency != "IRT" and order.total_amount_currency:
        total_price = f"{order.total_amount_currency:,.2f} {order.currency} (معادل {order.total_amount_irr:,.0f} تومان)"

    keyboard_buttons = []
    is_https = settings.WEBAPP_URL.strip().startswith("https://")
    orders_webapp_url = f"{settings.clean_webapp_url}?tab=orders"

    email_line = (
        f"\n📧 <b>اکانت هدف:</b> <code>{html.escape(order.service_account_email)}</code>"
        if getattr(order, "service_account_email", None)
        else ""
    )

    if status_str == OrderStatus.APPROVED.value:
        title = "🎉 <b>پرداخت سفارش شما تایید شد!</b>"
        body = (
            f"واریزی شما توسط بخش مالی تایید گردید و سفارش وارد صف فعالسازی دیجیتال شد. ✨"
            f"{email_line}\n\n"
            "⚡ <b>وضعیت کنونی:</b> در صف فعالسازی سرویس روی اکانت شما\n"
            "به محض فعالسازی پرمیوم یا آماده‌سازی اشتراک، نتیجه از همین طریق برای شما ارسال می‌شود."
        )

    elif status_str == OrderStatus.PROCESSING.value:
        title = "⚙️ <b>اشتراک شما در حال فعالسازی است</b>"
        body = (
            f"کارشناس فنی هم‌اکنون در حال فعالسازی سرویس روی اکانت شما می‌باشد. ⏳"
            f"{email_line}\n\n"
            "لطفاً تا پایان فعالسازی، از تغییر رمز عبور اکانت خودداری فرمایید."
        )

    elif status_str == OrderStatus.NEED_ACTION.value:
        title = "⚠️ <b>نیاز به اصلاح اطلاعات اکانت اسپاتیفای</b>"
        reason = (
            extra.get("reason")
            or getattr(order, "credential_issue_note", None)
            or "ایمیل یا رمز عبور اکانت اسپاتیفای نیاز به بررسی و اصلاح دارد."
        )
        body = (
            f"هنگام فعالسازی سفارش شما مورد زیر مشاهده شد:{email_line}\n\n"
            f"🔸 <b>توضیح کارشناس:</b> {html.escape(str(reason))}\n\n"
            "👇 لطفاً روی دکمه زیر بزنید و اطلاعات اکانت خود را ویرایش کنید تا سفارش فوراً به صف فعالسازی برگردد:"
        )
        edit_btn = (
            InlineKeyboardButton(
                text="✏️ اصلاح اطلاعات اکانت در مینی‌اپ",
                web_app=WebAppInfo(url=orders_webapp_url),
            )
            if is_https
            else InlineKeyboardButton(
                text="✏️ اصلاح اطلاعات اکانت در مینی‌اپ",
                url=orders_webapp_url,
            )
        )
        keyboard_buttons.append([edit_btn])

    elif status_str == OrderStatus.SHIPPED.value:
        title = "🚀 <b>اشتراک شما فعال و تحویل داده شد!</b>"
        details = []
        if getattr(order, "service_account_email", None):
            details.append(
                f"📧 <b>اکانت هدف:</b> <code>{html.escape(order.service_account_email)}</code>"
            )
        if getattr(order, "subscription_expires_at", None):
            try:
                j_exp = jdatetime.datetime.fromgregorian(
                    datetime=order.subscription_expires_at
                ).strftime("%Y/%m/%d")
                details.append(f"🗓 <b>تاریخ اعتبار اشتراک:</b> {j_exp}")
            except Exception:
                pass
        if getattr(order, "shipping_note", None):
            details.append(
                f"📝 <b>توضیحات فعالسازی:</b> {html.escape(order.shipping_note)}"
            )

        delivered_secret = ""
        try:
            delivered_secret = order.decrypted_delivered_credentials
        except Exception:
            delivered_secret = ""

        payload_block = ""
        if delivered_secret:
            payload_block = (
                "\n\n🔐 <b>اطلاعات اشتراک / کانفیگ تحویلی (برای کپی لمس کنید):</b>\n"
                f"<pre><code>{html.escape(delivered_secret)}</code></pre>"
            )

        info_section = ("\n".join(details) + "\n") if details else ""
        body = (
            f"سفارش دیجیتال شما با موفقیت فعال و تحویل گردید! 🎧✨\n\n"
            f"{info_section}"
            f"{payload_block}\n\n"
            f"پیش از پایان مهلت اشتراک، یادآور تمدید برای شما ارسال خواهد شد. از اعتماد شما سپاسگزاریم! 💚"
        )

    elif status_str == OrderStatus.REJECTED.value:
        title = "❌ <b>عدم تایید فیش / سفارش</b>"
        reason = (
            extra.get("reason")
            or order.reject_reason
            or "فیش واریزی مورد تایید قرار نگرفت."
        )
        body = (
            f"فیش واریزی ارسال‌شده برای سفارش شما تایید نگردید.\n\n"
            f"⚠️ <b>علت:</b> {html.escape(str(reason))}\n\n"
            f"در صورتی که مبلغ از حسابتان کسر شده یا نیاز به ارسال مجدد فیش دارید، با پشتیبانی در ارتباط باشید."
        )

    elif status_str == OrderStatus.CANCELLED.value:
        title = "🚫 <b>سفارش شما لغو شد</b>"
        reason = (
            extra.get("reason")
            or order.reject_reason
            or "سفارش توسط مدیریت یا عدم واریز لغو گردید."
        )
        body = (
            f"این سفارش لغو شده است.\n\n"
            f"علت: {html.escape(str(reason))}\n\n"
            f"جهت کسب اطلاعات بیشتر می‌توانید با پشتیبانی هماهنگ فرمایید."
        )

    else:
        status_fa = (
            OrderStatus(status_str).fa_title
            if status_str in OrderStatus.__members__
            else status_str
        )
        title = f"🔔 <b>بروزرسانی وضعیت سفارش: {status_fa}</b>"
        body = f"وضعیت سفارش شما به <b>{status_fa}</b> تغییر یافت."

    msg = (
        f"{title}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🔖 <b>شماره سفارش:</b> <code>{order.order_number}</code>\n"
        f"💰 <b>مبلغ کل:</b> {total_price}\n"
        f"🎧 <b>سرویس‌های سفارش:</b>\n{items_summary}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{body}"
    )

    from app.services.storefront_settings import resolve_telegram_support_url

    sup_url = resolve_telegram_support_url(
        getattr(settings, "TELEGRAM_SUPPORT", None)
        or getattr(settings, "support_chat_username", None)
    )
    if sup_url:
        keyboard_buttons.append(
            [
                InlineKeyboardButton(
                    text="💬 ارتباط با پشتیبانی", url=sup_url
                )
            ]
        )

    kb = (
        InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
        if keyboard_buttons
        else None
    )
    return msg, kb


async def send_order_followup_to_customer(
    bot: Bot,
    session: AsyncSession,
    order_id: int,
    new_status: str,
    extra_data: Optional[dict] = None,
) -> bool:
    """
    Loads order with relationships, generates rich notification,
    and sends follow-up telegram message to customer.
    """
    try:
        stmt = (
            select(Order)
            .options(selectinload(Order.user), selectinload(Order.items))
            .where(Order.id == order_id)
        )
        res = await session.execute(stmt)
        order = res.scalar_one_or_none()

        if (
            not order
            or not order.user
            or not order.user.telegram_id
            or order.user.telegram_id <= 0
        ):
            logger.info(
                f"Order #{order_id} has no valid customer telegram_id to notify."
            )
            return False

        msg, kb = format_order_followup_message(order, new_status, extra_data)

        await bot.send_message(
            chat_id=order.user.telegram_id,
            text=msg,
            parse_mode="HTML",
            reply_markup=kb,
            disable_web_page_preview=True,
        )
        logger.info(
            f"Sent follow-up notification to customer {order.user.telegram_id} for order #{order.order_number} ({new_status})"
        )
        return True

    except Exception as e:
        logger.warning(
            f"Failed to send follow-up notification for order #{order_id} ({new_status}): {e}"
        )
        return False
