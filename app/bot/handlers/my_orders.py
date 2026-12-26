import html
import logging
from aiogram import Router, F
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    WebAppInfo,
)
from aiogram.fsm.context import FSMContext
from sqlalchemy.future import select
from sqlalchemy import desc
from sqlalchemy.orm import selectinload
import jdatetime

from app.config import settings
from app.database import get_session_context
from app.models.user import User
from app.models.order import Order, OrderStatus
from app.models.card import BankCard
from app.bot.states import CheckoutStates

logger = logging.getLogger("store_bot.my_orders")
router = Router(name="my_orders_router")


@router.message(
    F.text.in_(
        ["📦 پیگیری سفارش‌ها", "📦 پیگیری سفارش‌های من", "پیگیری سفارش", "پیگیری سفارشات"]
    )
)
@router.callback_query(F.data == "my_orders")
async def show_my_orders(event: Message | CallbackQuery):
    """List recent orders placed by this customer with digital subscription details"""
    message = event if isinstance(event, Message) else event.message
    user_tg_id = event.from_user.id
    if isinstance(event, CallbackQuery):
        await event.answer()
    async with get_session_context() as session:
        user_res = await session.execute(
            select(User).where(User.telegram_id == user_tg_id)
        )
        user = user_res.scalar_one_or_none()
        if not user:
            await message.answer(
                "📦 <b>شما هنوز هیچ سفارشی در فروشگاه ثبت نکرده‌اید!</b>\n\n"
                "پس از ثبت اولین خرید، می‌توانید وضعیت اشتراک اسپاتیفای یا کانفیگ VPN خود را در اینجا پیگیری کنید.",
                parse_mode="HTML",
            )
            return

        orders_res = await session.execute(
            select(Order)
            .options(selectinload(Order.items), selectinload(Order.spotify_family))
            .where(Order.user_id == user.id)
            .order_by(desc(Order.created_at))
            .limit(6)
        )
        orders = orders_res.scalars().all()

        if not orders:
            await message.answer(
                "📦 <b>شما هنوز هیچ سفارشی در فروشگاه ثبت نکرده‌اید!</b>\n\n"
                "پس از ثبت اولین خرید، می‌توانید وضعیت اشتراک اسپاتیفای یا کانفیگ VPN خود را در اینجا پیگیری کنید.",
                parse_mode="HTML",
            )
            return

        await message.answer(
            f"📦 <b>لیست {len(orders)} سفارش اخیر شما:</b>\n"
            f"<i>برای مشاهده کانفیگ‌ها یا اصلاح اطلاعات اکانت اسپاتیفای می‌توانید از مینی‌اپ نیز استفاده فرمایید.</i>",
            parse_mode="HTML",
        )

        is_https = settings.WEBAPP_URL.strip().startswith("https://")
        orders_url = f"{settings.clean_webapp_url}?tab=orders"

        for o in orders:
            j_date = jdatetime.datetime.fromgregorian(datetime=o.created_at).strftime(
                "%Y/%m/%d - %H:%M"
            )
            status_badge = (
                OrderStatus(o.status).fa_title
                if o.status in OrderStatus.__members__
                else o.status
            )
            items_summary = ", ".join(
                [f"{html.escape(it.product_title)} (×{it.quantity})" for it in o.items]
            )

            card_lines = [
                f"🔖 <b>شماره سفارش:</b> <code>{o.order_number}</code>",
                f"🗓 <b>تاریخ ثبت:</b> {j_date}",
                f"🎧 <b>سرویس‌ها:</b> {items_summary}",
                f"💰 <b>مبلغ نهایی:</b> <b>{o.total_amount_irr:,.0f} تومان</b>",
                f"🚦 <b>وضعیت:</b> {status_badge}",
            ]

            if getattr(o, "service_account_email", None):
                card_lines.append(
                    f"📧 <b>اکانت هدف:</b> <code>{html.escape(o.service_account_email)}</code>"
                )

            if getattr(o, "subscription_expires_at", None):
                try:
                    j_exp = jdatetime.datetime.fromgregorian(
                        datetime=o.subscription_expires_at
                    ).strftime("%Y/%m/%d")
                    card_lines.append(f"⏳ <b>اعتبار اشتراک تا:</b> {j_exp}")
                except Exception:
                    pass

            kb_rows = []
            if o.status == OrderStatus.NEED_ACTION.value:
                issue = (
                    getattr(o, "credential_issue_note", None)
                    or "ایمیل یا رمز اکانت نیاز به بررسی دارد."
                )
                card_lines.append(f"⚠️ <b>علت نیاز به اصلاح:</b> {html.escape(issue)}")
                edit_btn = (
                    InlineKeyboardButton(
                        text="✏️ اصلاح ایمیل/رمز اسپاتیفای در مینی‌اپ",
                        web_app=WebAppInfo(url=orders_url),
                    )
                    if is_https
                    else InlineKeyboardButton(
                        text="✏️ اصلاح ایمیل/رمز اسپاتیفای",
                        url=orders_url,
                    )
                )
                kb_rows.append([edit_btn])

            if o.status == OrderStatus.SHIPPED.value:
                if o.shipping_note:
                    card_lines.append(
                        f"📝 <b>توضیحات فعالسازی:</b> {html.escape(o.shipping_note)}"
                    )
                try:
                    dec_payload = o.decrypted_delivered_credentials
                except Exception:
                    dec_payload = ""
                if dec_payload:
                    card_lines.append(
                        f"\n🔐 <b>اطلاعات / کانفیگ تحویلی:</b>\n<pre><code>{html.escape(dec_payload)}</code></pre>"
                    )

            if o.reject_reason and o.status == OrderStatus.REJECTED.value:
                card_lines.append(
                    f"⚠️ <i>علت رد فیش: {html.escape(o.reject_reason)}</i>"
                )

            if o.status == OrderStatus.PENDING_PAYMENT.value:
                card_lines.append(
                    "⚠️ <i>این سفارش در انتظار پرداخت است. جهت تکمیل سفارش دکمه زیر را لمس کنید:</i>"
                )
                kb_rows.append(
                    [
                        InlineKeyboardButton(
                            text="💳 پرداخت و ارسال فیش واریزی 📤",
                            callback_data=f"pay_order:{o.id}",
                        )
                    ]
                )

            kb = InlineKeyboardMarkup(inline_keyboard=kb_rows) if kb_rows else None
            await message.answer(
                "\n".join(card_lines),
                reply_markup=kb,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )


@router.callback_query(F.data.startswith("pay_order:"))
async def cb_pay_order(query: CallbackQuery, state: FSMContext):
    """Initiate payment and receipt upload for a pending order"""
    order_id = int(query.data.split(":")[1])
    async with get_session_context() as session:
        o_res = await session.execute(
            select(Order)
            .options(selectinload(Order.bank_card))
            .where(Order.id == order_id)
        )
        order = o_res.scalar_one_or_none()
        if not order:
            await query.answer("سفارش یافت نشد!", show_alert=True)
            return

        if order.status != OrderStatus.PENDING_PAYMENT.value:
            await query.answer("این سفارش در انتظار پرداخت نمی‌باشد.", show_alert=True)
            return

        # Find assigned bank card or default active card
        card = order.bank_card
        if not card:
            c_res = await session.execute(
                select(BankCard)
                .where(BankCard.is_active.is_(True))
                .order_by(BankCard.usage_count.asc())
            )
            card = c_res.scalars().first()

        card_info = ""
        if card:
            card_info = (
                f"💳 <b>شماره کارت بانکی:</b>\n<code>{card.formatted_card_number}</code>\n"
                f"👤 <b>نام صاحب حساب:</b> {card.cardholder_name}\n"
                f"🏦 <b>بانک عامل:</b> {card.bank_name}\n"
            )
            if card.iban:
                card_info += f"🔢 <b>شماره شبا:</b> <code>{card.iban}</code>\n"
            if card.instructions:
                card_info += f"ℹ️ <i>{card.instructions}</i>\n"

        msg_text = (
            f"🧾 <b>اطلاعات پرداخت سفارش شماره <code>{order.order_number}</code>:</b>\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"💰 <b>مبلغ قابل پرداخت:</b> <b>{order.total_amount_irr:,.0f} تومان</b>\n\n"
            f"{card_info}\n"
            f"📸 <b>لطفاً تصویر فیش واریزی یا اسکرین‌شات رسید تراکنش خود را ارسال فرمایید:</b>\n"
            f"<i>(عکس یا فایل تصویری رسید را در همین گفتگو ارسال نمایید)</i>"
        )

        await query.message.answer(msg_text, parse_mode="HTML")
        await state.set_state(CheckoutStates.waiting_for_receipt_photo)
        await state.update_data(order_id=order.id)
        await query.answer()
