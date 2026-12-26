from datetime import datetime, timezone, timedelta
from typing import Optional, List, Tuple
import re
import jdatetime
from fastapi import APIRouter, Request, Depends, Body, status, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy.future import select
from sqlalchemy import desc, func
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession
from pathlib import Path

from app.database import get_db
from app.models.order import Order, OrderStatus, OrderItem
from app.models.family import SpotifyFamily
from app.web.auth import require_permission
from app.models.admin_user import AdminUser
from app.bot.bot_instance import bot
from app.services.inventory import deduct_order_inventory, restore_order_inventory
from app.services.fulfillment_service import (
    try_auto_fulfill_digital_order,
    fulfill_order_and_activate_subscription,
    flag_order_credential_issue,
)
from app.services.reporting import (
    update_receipt_status_in_group,
    send_low_stock_alert,
    send_active_order_card,
    format_order_telegram_block,
    send_orders_to_supergroup,
)
from app.services.order_followup import send_order_followup_to_customer
from app.services.excel_exporter import export_orders_to_excel
from app.services.gamification import (
    award_loyalty_points,
    refund_order_wallet_if_needed,
)

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

router = APIRouter()


class OrderEditRequest(BaseModel):
    status: str
    tracking_code: Optional[str] = None
    admin_note: Optional[str] = None
    notify_customer: bool = True
    total_amount_irr: Optional[int] = None


class DispatchTrackingRequest(BaseModel):
    delivery_type: str = "DIGITAL"
    tracking_code: Optional[str] = None
    courier_phone: Optional[str] = None
    courier_name: Optional[str] = None
    pickup_address: Optional[str] = None
    pickup_hours: Optional[str] = None
    shipping_note: Optional[str] = None
    new_status: str = "SHIPPED"
    notify_customer: bool = True
    spotify_family_id: Optional[int] = None
    delivered_credentials: Optional[str] = None
    activation_note: Optional[str] = None
    duration_days: Optional[int] = None
    credential_issue_note: Optional[str] = None
    force_overfill_family: bool = False


@router.get("/orders", response_class=HTMLResponse)
async def orders_list(
    request: Request,
    status: Optional[str] = None,
    admin: AdminUser = Depends(require_permission("orders")),
    db: AsyncSession = Depends(get_db),
):
    query = (
        select(Order)
        .options(
            selectinload(Order.items).selectinload(OrderItem.product),
            selectinload(Order.user),
            selectinload(Order.bank_card),
            selectinload(Order.spotify_family),
        )
        .order_by(desc(Order.created_at))
    )

    if status and status in OrderStatus.__members__:
        query = query.where(Order.status == status)

    res = await db.execute(query)
    orders = res.scalars().all()

    families_res = await db.execute(
        select(SpotifyFamily)
        .options(selectinload(SpotifyFamily.members))
        .order_by(desc(SpotifyFamily.id))
    )
    families = families_res.scalars().all()

    # Calculate count of orders per status for badges in tabs
    counts_res = await db.execute(
        select(Order.status, func.count(Order.id)).group_by(Order.status)
    )
    status_counts_raw = dict(counts_res.all())

    total_count_res = await db.execute(select(func.count(Order.id)))
    total_count = total_count_res.scalar() or 0

    counts = {
        "all": total_count,
        "INQUIRY": status_counts_raw.get(OrderStatus.INQUIRY.value, 0),
        "PENDING_PAYMENT": status_counts_raw.get(OrderStatus.PENDING_PAYMENT.value, 0),
        "PENDING_APPROVAL": status_counts_raw.get(
            OrderStatus.PENDING_APPROVAL.value, 0
        ),
        "APPROVED": status_counts_raw.get(OrderStatus.APPROVED.value, 0),
        "PROCESSING": status_counts_raw.get(OrderStatus.PROCESSING.value, 0),
        "NEED_ACTION": status_counts_raw.get(OrderStatus.NEED_ACTION.value, 0),
        "SHIPPED": status_counts_raw.get(OrderStatus.SHIPPED.value, 0),
        "REJECTED": status_counts_raw.get(OrderStatus.REJECTED.value, 0),
        "CANCELLED": status_counts_raw.get(OrderStatus.CANCELLED.value, 0),
    }

    return templates.TemplateResponse(
        request=request,
        name="orders.html",
        context={
            "active_page": "orders",
            "current_admin": admin,
            "orders": orders,
            "families": families,
            "current_filter": status or "",
            "counts": counts,
        },
    )


def _build_orders_date_filter(
    date_range: Optional[str],
    from_date_str: Optional[str] = None,
    to_date_str: Optional[str] = None,
) -> Tuple[Optional[datetime], Optional[datetime], str]:
    """Helper to build start_dt, end_dt in UTC from date_range or custom range."""
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    tehran_now = now_utc + timedelta(hours=3, minutes=30)
    tehran_today_start = tehran_now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start_utc = tehran_today_start - timedelta(hours=3, minutes=30)

    start_dt = None
    end_dt = None
    desc = "تمام سفارشات"

    dr = (date_range or "all").lower().strip()

    if dr == "today":
        start_dt = today_start_utc
        desc = "سفارشات امروز"
    elif dr == "yesterday":
        start_dt = today_start_utc - timedelta(days=1)
        end_dt = today_start_utc
        desc = "سفارشات دیروز"
    elif dr == "last_7_days":
        start_dt = today_start_utc - timedelta(days=7)
        desc = "سفارشات ۷ روز اخیر"
    elif dr == "last_30_days":
        start_dt = today_start_utc - timedelta(days=30)
        desc = "سفارشات ۳۰ روز اخیر"
    elif dr == "this_month":
        try:
            j_now = jdatetime.datetime.now()
            j_month_start = j_now.replace(day=1, hour=0, minute=0, second=0)
            g_month_start = j_month_start.togregorian()
            start_dt = g_month_start - timedelta(hours=3, minutes=30)
            desc = f"سفارشات ماه جاری ({j_now.strftime('%B')})"
        except Exception:
            start_dt = today_start_utc - timedelta(days=30)
            desc = "سفارشات ماه جاری"
    elif dr == "custom" or from_date_str or to_date_str:
        desc_parts = []
        if from_date_str and str(from_date_str).strip():
            f_clean = str(from_date_str).strip()
            try:
                if "/" in f_clean and 1300 < int(f_clean.split("/")[0]) < 1500:
                    jy, jm, jd = [int(x) for x in f_clean.split("/")]
                    start_dt = jdatetime.datetime(jy, jm, jd).togregorian() - timedelta(
                        hours=3, minutes=30
                    )
                else:
                    start_dt = datetime.strptime(f_clean, "%Y-%m-%d")
                desc_parts.append(f"از {f_clean}")
            except Exception:
                pass
        if to_date_str and str(to_date_str).strip():
            t_clean = str(to_date_str).strip()
            try:
                if "/" in t_clean and 1300 < int(t_clean.split("/")[0]) < 1500:
                    jy, jm, jd = [int(x) for x in t_clean.split("/")]
                    end_dt = (
                        jdatetime.datetime(jy, jm, jd) + jdatetime.timedelta(days=1)
                    ).togregorian() - timedelta(hours=3, minutes=30)
                else:
                    end_dt = datetime.strptime(t_clean, "%Y-%m-%d") + timedelta(days=1)
                desc_parts.append(f"تا {t_clean}")
            except Exception:
                pass
        if desc_parts:
            desc = "بازه سفارشی (" + " ".join(desc_parts) + ")"

    return start_dt, end_dt, desc


async def _fetch_filtered_orders(
    db: AsyncSession,
    status: Optional[str] = None,
    date_range: Optional[str] = "all",
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
) -> Tuple[List[Order], str]:
    query = (
        select(Order)
        .options(
            selectinload(Order.items).selectinload(OrderItem.product),
            selectinload(Order.user),
            selectinload(Order.bank_card),
            selectinload(Order.spotify_family),
        )
        .order_by(desc(Order.created_at))
    )

    clean_status = status.strip() if status else None
    if (
        clean_status
        and clean_status != "all"
        and clean_status in OrderStatus.__members__
    ):
        query = query.where(Order.status == clean_status)

    start_dt, end_dt, date_desc = _build_orders_date_filter(
        date_range, from_date, to_date
    )
    if start_dt:
        query = query.where(Order.created_at >= start_dt)
    if end_dt:
        query = query.where(Order.created_at < end_dt)

    query = query.execution_options(yield_per=1000)
    res = await db.stream_scalars(query)

    orders = []
    async for partition in res.partitions(100):
        orders.extend(partition)

    filter_desc_parts = [date_desc]
    if (
        clean_status
        and clean_status != "all"
        and clean_status in OrderStatus.__members__
    ):
        status_enum = getattr(OrderStatus, clean_status, None)
        st_title = status_enum.fa_title if status_enum else clean_status
        filter_desc_parts.append(f"وضعیت «{st_title}»")

    full_filter_desc = " | ".join(filter_desc_parts)
    return orders, full_filter_desc


@router.get("/orders/export")
async def export_orders_excel(
    status: Optional[str] = None,
    date_range: Optional[str] = "all",
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    cols: Optional[str] = None,
    columns: Optional[List[str]] = Query(None),
    admin: AdminUser = Depends(require_permission("orders")),
    db: AsyncSession = Depends(get_db),
):
    """Generate and download customizable orders list in Excel format"""
    orders, filter_desc = await _fetch_filtered_orders(
        db, status=status, date_range=date_range, from_date=from_date, to_date=to_date
    )

    selected_cols: Optional[List[str]] = None
    if columns:
        selected_cols = [c.strip() for c in columns if c.strip()]
    elif cols:
        selected_cols = [c.strip() for c in cols.split(",") if c.strip()]

    excel_bytes = export_orders_to_excel(orders, selected_columns=selected_cols)
    status_suffix = f"_{status.lower()}" if (status and status != "all") else ""
    date_suffix = f"_{date_range}" if (date_range and date_range != "all") else ""
    filename = f"orders_report{status_suffix}{date_suffix}_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    return Response(
        content=excel_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.post("/orders/send-to-supergroup")
async def send_orders_to_supergroup_route(
    request: Request,
    admin: AdminUser = Depends(require_permission("orders")),
    db: AsyncSession = Depends(get_db),
):
    """
    Format selected orders columns into readable text messages and send them
    directly to the management supergroup orders topic.
    """
    status_filter: Optional[str] = None
    date_range: Optional[str] = "all"
    from_date: Optional[str] = None
    to_date: Optional[str] = None
    selected_cols: Optional[List[str]] = None

    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            body = await request.json()
            status_filter = body.get("status")
            date_range = body.get("date_range", "all")
            from_date = body.get("from_date")
            to_date = body.get("to_date")
            if body.get("columns"):
                selected_cols = [
                    str(c).strip() for c in body.get("columns") if str(c).strip()
                ]
            elif body.get("cols"):
                selected_cols = [
                    str(c).strip()
                    for c in str(body.get("cols")).split(",")
                    if str(c).strip()
                ]
        except Exception:
            pass
    else:
        form = await request.form()
        status_filter = form.get("status")
        date_range = form.get("date_range", "all")
        from_date = form.get("from_date")
        to_date = form.get("to_date")
        cols_list = form.getlist("columns")
        if cols_list:
            selected_cols = [str(c).strip() for c in cols_list if str(c).strip()]
        elif form.get("cols"):
            selected_cols = [
                str(c).strip()
                for c in str(form.get("cols")).split(",")
                if str(c).strip()
            ]

    orders, filter_desc = await _fetch_filtered_orders(
        db,
        status=status_filter,
        date_range=date_range,
        from_date=from_date,
        to_date=to_date,
    )
    if not orders:
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "detail": "هیچ سفارشی با فیلترهای انتخابی یافت نشد.",
            },
        )

    admin_name = admin.full_name or admin.username or "مدیریت"
    success, message, sent_count = await send_orders_to_supergroup(
        bot=bot,
        session=db,
        orders=orders,
        selected_columns=selected_cols,
        filter_desc=filter_desc,
        admin_name=admin_name,
    )

    if not success:
        return JSONResponse(
            status_code=400,
            content={"success": False, "detail": message},
        )

    return {
        "success": True,
        "message": message,
        "sent_count": sent_count,
        "order_count": len(orders),
    }


@router.post("/orders/export-text")
async def export_orders_text_route(
    request: Request,
    admin: AdminUser = Depends(require_permission("orders")),
    db: AsyncSession = Depends(get_db),
):
    """
    Generate plain text summary of filtered orders with selected columns for viewing and copying.
    """
    status_filter: Optional[str] = None
    date_range: Optional[str] = "all"
    from_date: Optional[str] = None
    to_date: Optional[str] = None
    selected_cols: Optional[List[str]] = None

    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            body = await request.json()
            status_filter = body.get("status")
            date_range = body.get("date_range", "all")
            from_date = body.get("from_date")
            to_date = body.get("to_date")
            if body.get("columns"):
                selected_cols = [
                    str(c).strip() for c in body.get("columns") if str(c).strip()
                ]
            elif body.get("cols"):
                selected_cols = [
                    str(c).strip()
                    for c in str(body.get("cols")).split(",")
                    if str(c).strip()
                ]
        except Exception:
            pass
    else:
        form = await request.form()
        status_filter = form.get("status")
        date_range = form.get("date_range", "all")
        from_date = form.get("from_date")
        to_date = form.get("to_date")
        cols_list = form.getlist("columns")
        if cols_list:
            selected_cols = [str(c).strip() for c in cols_list if str(c).strip()]
        elif form.get("cols"):
            selected_cols = [
                str(c).strip()
                for c in str(form.get("cols")).split(",")
                if str(c).strip()
            ]

    orders, filter_desc = await _fetch_filtered_orders(
        db,
        status=status_filter,
        date_range=date_range,
        from_date=from_date,
        to_date=to_date,
    )

    valid_cols = (
        [c.strip() for c in selected_cols if c and c.strip()]
        if selected_cols
        else [
            "order_number",
            "created_at",
            "status",
            "customer_name",
            "customer_phone",
            "total_amount_irr",
            "delivery_type",
            "items_summary",
        ]
    )

    try:
        j_now = jdatetime.datetime.now().strftime("%Y/%m/%d - %H:%M")
    except Exception:
        j_now = datetime.now().strftime("%Y/%m/%d %H:%M")

    header = (
        f"📋 گزارش متنی سفارشات\n"
        f"🗓 تاریخ گزارش: {j_now}\n"
        f"🔍 فیلتر: {filter_desc}\n"
        f"🧾 تعداد سفارشات: {len(orders)} مورد\n"
        f"━━━━━━━━━━━━━━━━━━━\n\n"
    )

    if not orders:
        full_text = (
            header
            + "هیچ سفارشی با فیلترهای انتخابی یافت نشد.\n\n━━━━━━━━━━━━━━━━━━━\n🤖 سامانه مدیریت فروشگاه"
        )
        return {
            "success": True,
            "text": full_text,
            "order_count": 0,
            "filter_desc": filter_desc,
        }

    blocks = []
    for idx, o in enumerate(orders, 1):
        raw_block = format_order_telegram_block(o, valid_cols, idx)
        # Strip HTML tags for clean clipboard copying
        clean_block = re.sub(r"<[^>]+>", "", raw_block)
        blocks.append(clean_block)

    full_text = (
        header
        + "\n\n".join(blocks)
        + "\n\n━━━━━━━━━━━━━━━━━━━\n🤖 سامانه مدیریت فروشگاه"
    )

    return {
        "success": True,
        "text": full_text,
        "order_count": len(orders),
        "filter_desc": filter_desc,
    }


@router.post("/api/orders/{order_id}/edit")
async def api_edit_order(
    order_id: int,
    payload: OrderEditRequest,
    admin: AdminUser = Depends(require_permission("orders_edit_shipping")),
    db: AsyncSession = Depends(get_db),
):
    """Admin manual update of order status, tracking code, and customer notification"""
    if payload.status not in OrderStatus.__members__:
        raise HTTPException(
            status_code=400, detail=f"وضعیت نامعتبر است: {payload.status}"
        )

    res = await db.execute(
        select(Order)
        .options(
            selectinload(Order.items),
            selectinload(Order.user),
            selectinload(Order.bank_card),
        )
        .where(Order.id == order_id)
    )
    order = res.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="سفارش مورد نظر یافت نشد")

    old_status = order.status
    new_status = payload.status
    order.status = new_status

    # Tracking code update
    if payload.tracking_code is not None:
        clean_code = payload.tracking_code.strip()
        order.tracking_code = clean_code if clean_code else None

    # Price / Total Amount update (especially for catalog inquiry quotes)
    if payload.total_amount_irr is not None and payload.total_amount_irr > 0:
        order.total_amount_irr = payload.total_amount_irr
        order.items_total_irr = payload.total_amount_irr
        if order.items:
            order.items[0].unit_price_irr = payload.total_amount_irr // max(
                1, order.items[0].quantity
            )
            order.items[0].total_price_irr = payload.total_amount_irr

    # Status specific actions
    if new_status == OrderStatus.APPROVED.value:
        if not order.approved_at:
            order.approved_at = datetime.now(timezone.utc).replace(tzinfo=None)
        order.approved_by = f"وب‌پنل ({admin})"

        # Deduct inventory if not previously approved
        if old_status in [
            OrderStatus.PENDING_PAYMENT.value,
            OrderStatus.PENDING_APPROVAL.value,
        ]:
            try:
                low_stock_prods = await deduct_order_inventory(db, order.id)
                for p in low_stock_prods:
                    try:
                        await send_low_stock_alert(bot, db, p)
                    except Exception:
                        pass
            except Exception:
                pass

        # Try auto-fulfillment from Digital Vault if configured
        auto_fulfilled = False
        try:
            auto_fulfilled = await try_auto_fulfill_digital_order(bot, db, order.id)
        except Exception:
            pass

        # Send active order card to Supergroup if not already auto-fulfilled
        if not auto_fulfilled:
            try:
                await send_active_order_card(bot, db, order.id)
            except Exception:
                pass

    elif new_status == OrderStatus.SHIPPED.value:
        try:
            ok, msg, _ = await fulfill_order_and_activate_subscription(
                session=db,
                order=order,
                admin_label=f"وب‌پنل ({admin})",
            )
            if not ok and not order.shipped_at:
                order.shipped_at = datetime.now(timezone.utc).replace(tzinfo=None)
                order.shipped_by = f"وب‌پنل ({admin})"
        except Exception:
            if not order.shipped_at:
                order.shipped_at = datetime.now(timezone.utc).replace(tzinfo=None)
            order.shipped_by = f"وب‌پنل ({admin})"

    elif new_status in [OrderStatus.REJECTED.value, OrderStatus.CANCELLED.value]:
        if payload.admin_note:
            order.reject_reason = payload.admin_note
        await refund_order_wallet_if_needed(db, order, reason=payload.admin_note or "")
        await restore_order_inventory(db, order.id)

    await db.commit()

    # Sync order status to WooCommerce
    try:
        from app.services.woocommerce import update_wc_order_status

        await update_wc_order_status(db, order.id, new_status)
    except Exception:
        pass

    # Update Supergroup topic
    try:
        await update_receipt_status_in_group(
            bot=bot,
            session=db,
            order=order,
            new_status=OrderStatus(new_status),
            admin_name=f"وب‌پنل ({admin})",
            reason=payload.admin_note,
        )
    except Exception:
        pass

    # Notify Customer in Telegram
    if payload.notify_customer:
        try:
            await send_order_followup_to_customer(
                bot=bot,
                session=db,
                order_id=order.id,
                new_status=new_status,
                extra_data={"reason": payload.admin_note},
            )
        except Exception:
            pass

    return JSONResponse(
        {
            "success": True,
            "message": f"وضعیت سفارش {order.order_number} با موفقیت به روزرسانی شد.",
            "status": order.status,
            "tracking_code": order.tracking_code,
        }
    )


@router.post("/api/orders/{order_id}/approve")
async def api_approve_order(
    order_id: int,
    admin: AdminUser = Depends(require_permission("receipts")),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(
        select(Order)
        .options(
            selectinload(Order.user),
            selectinload(Order.bank_card),
            selectinload(Order.items),
        )
        .where(Order.id == order_id)
    )
    order = res.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="سفارش یافت نشد")

    admin_display = admin.full_name or admin.username
    order.status = OrderStatus.APPROVED.value
    order.approved_by = f"وب‌پنل ({admin_display})"
    order.approved_at = datetime.now(timezone.utc).replace(tzinfo=None)
    await db.commit()

    # Award loyalty points
    await award_loyalty_points(db, order.id)

    # Sync order status to WooCommerce
    try:
        from app.services.woocommerce import update_wc_order_status

        await update_wc_order_status(db, order.id, "APPROVED")
    except Exception:
        pass

    # Deduct stock
    low_stock_prods = await deduct_order_inventory(db, order.id)

    # Try auto-fulfillment from Digital Vault for auto-deliver products
    auto_fulfilled = False
    try:
        auto_fulfilled = await try_auto_fulfill_digital_order(bot, db, order.id)
    except Exception:
        pass

    # Update Supergroup topic
    try:
        await update_receipt_status_in_group(
            bot=bot,
            session=db,
            order=order,
            new_status=OrderStatus.SHIPPED if auto_fulfilled else OrderStatus.APPROVED,
            admin_name=f"وب‌پنل ({admin_display})",
        )
    except Exception:
        pass

    # Post to Active Orders topic for activation if not already auto-fulfilled
    if not auto_fulfilled:
        try:
            await send_active_order_card(bot, db, order.id)
        except Exception:
            pass

    # Low stock alerts in Supergroup
    for p in low_stock_prods:
        try:
            await send_low_stock_alert(bot, db, p)
        except Exception:
            pass

    # Notify Customer in Telegram (auto-fulfillment sends SHIPPED message itself)
    if not auto_fulfilled:
        try:
            await send_order_followup_to_customer(
                bot, db, order.id, OrderStatus.APPROVED.value
            )
        except Exception:
            pass

    return JSONResponse({"success": True})


@router.post("/api/orders/{order_id}/reject")
async def api_reject_order(
    order_id: int,
    payload: dict = Body(...),
    admin: AdminUser = Depends(require_permission("receipts")),
    db: AsyncSession = Depends(get_db),
):
    reason = payload.get("reason", "فیش نامعتبر")
    res = await db.execute(
        select(Order)
        .options(
            selectinload(Order.user),
            selectinload(Order.bank_card),
            selectinload(Order.items),
        )
        .where(Order.id == order_id)
    )
    order = res.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="سفارش یافت نشد")

    admin_display = admin.full_name or admin.username
    order.status = OrderStatus.REJECTED.value
    order.approved_by = f"وب‌پنل ({admin_display})"
    order.reject_reason = reason
    await refund_order_wallet_if_needed(db, order, reason=reason)
    await db.commit()

    # Sync order status to WooCommerce
    try:
        from app.services.woocommerce import update_wc_order_status

        await update_wc_order_status(db, order.id, "REJECTED")
    except Exception:
        pass

    try:
        await update_receipt_status_in_group(
            bot=bot,
            session=db,
            order=order,
            new_status=OrderStatus.REJECTED,
            admin_name=f"وب‌پنل ({admin_display})",
            reason=reason,
        )
    except Exception:
        pass

    # Notify Customer
    try:
        await send_order_followup_to_customer(
            bot, db, order.id, OrderStatus.REJECTED.value, {"reason": reason}
        )
    except Exception:
        pass

    return JSONResponse({"success": True})


@router.post("/orders/{order_id}/ship")
async def mark_order_shipped(
    order_id: int,
    admin: AdminUser = Depends(require_permission("orders_edit_shipping")),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(
        select(Order)
        .options(selectinload(Order.user), selectinload(Order.items))
        .where(Order.id == order_id)
    )
    order = res.scalar_one_or_none()
    if order:
        admin_display = admin.full_name or admin.username
        order.status = OrderStatus.SHIPPED.value
        order.shipped_by = f"وب‌پنل ({admin_display})"
        if not order.shipped_at:
            order.shipped_at = datetime.now(timezone.utc).replace(tzinfo=None)
        await db.commit()

        # Sync order status to WooCommerce
        try:
            from app.services.woocommerce import update_wc_order_status

            await update_wc_order_status(db, order.id, "SHIPPED")
        except Exception:
            pass

        # Notify customer
        try:
            await send_order_followup_to_customer(
                bot, db, order.id, OrderStatus.SHIPPED.value
            )
        except Exception:
            pass

    return RedirectResponse("/admin/orders", status_code=status.HTTP_302_FOUND)


@router.get("/api/orders/{order_id}/credentials")
async def api_reveal_order_credentials(
    order_id: int,
    admin: AdminUser = Depends(require_permission("orders")),
    db: AsyncSession = Depends(get_db),
):
    """Reveal decrypted customer or delivered credentials for admin fulfillment."""
    res = await db.execute(select(Order).where(Order.id == order_id))
    order = res.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="سفارش یافت نشد")

    return JSONResponse(
        {
            "success": True,
            "order_id": order.id,
            "service_account_email": order.service_account_email or "",
            "service_account_mode": order.service_account_mode or "",
            "service_password": order.decrypted_service_password or "",
            "delivered_credentials": order.decrypted_delivered_credentials or "",
            "spotify_family_id": order.spotify_family_id,
            "credential_issue_note": order.credential_issue_note or "",
        }
    )


@router.post("/api/orders/{order_id}/dispatch-tracking")
async def api_dispatch_tracking(
    order_id: int,
    payload: DispatchTrackingRequest,
    admin: AdminUser = Depends(require_permission("orders_edit_shipping")),
    db: AsyncSession = Depends(get_db),
):
    """
    Digital fulfillment endpoint:
    - Assign Spotify Family & activate Subscription (SHIPPED)
    - Deliver VPN / Premade credentials
    - Flag NEED_ACTION when customer Spotify credentials are wrong / 2FA blocked
    - Update PROCESSING or activation note
    """
    res = await db.execute(
        select(Order)
        .options(
            selectinload(Order.user),
            selectinload(Order.items).selectinload(OrderItem.product),
            selectinload(Order.spotify_family),
        )
        .where(Order.id == order_id)
    )
    order = res.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="سفارش یافت نشد")

    admin_display = f"وب‌پنل ({admin.full_name or admin.username})"
    target_status = (payload.new_status or "SHIPPED").upper()

    # Optional non-status notes
    order.delivery_type = (payload.delivery_type or "DIGITAL").upper()
    if payload.tracking_code is not None and payload.tracking_code.strip():
        order.tracking_code = payload.tracking_code.strip()
    if payload.activation_note is not None:
        order.shipping_note = payload.activation_note.strip() or None
    elif payload.shipping_note is not None:
        order.shipping_note = payload.shipping_note.strip() or None

    # Branch 1: Credential issue (NEED_ACTION)
    if target_status == OrderStatus.NEED_ACTION.value:
        issue_note = (
            payload.credential_issue_note
            or payload.activation_note
            or "لطفاً ایمیل و رمز عبور اسپاتیفای را مجدداً بررسی و ارسال کنید."
        ).strip()
        await flag_order_credential_issue(
            bot=bot if payload.notify_customer else None,
            session=db,
            order=order,
            issue_reason=issue_note,
            admin_label=admin_display,
        )
        await db.commit()
        try:
            await update_receipt_status_in_group(
                bot=bot,
                session=db,
                order=order,
                new_status=OrderStatus.NEED_ACTION,
                admin_name=admin_display,
                reason=issue_note,
            )
        except Exception:
            pass
        return JSONResponse(
            {
                "success": True,
                "message": f"سفارش {order.order_number} جهت اصلاح اطلاعات اکانت به مشتری اطلاع‌رسانی شد.",
                "order_number": order.order_number,
                "status": order.status,
                "notification_sent": payload.notify_customer,
            }
        )

    # Branch 2: Full Activation & Subscription setup (SHIPPED)
    if target_status == OrderStatus.SHIPPED.value:
        ok, msg, created_subs = await fulfill_order_and_activate_subscription(
            session=db,
            order=order,
            admin_label=admin_display,
            spotify_family_id=payload.spotify_family_id,
            delivered_credentials=payload.delivered_credentials,
            activation_note=order.shipping_note,
            custom_duration_days=payload.duration_days,
            force_overfill_family=payload.force_overfill_family,
        )
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        await db.commit()

        try:
            from app.services.woocommerce import update_wc_order_status

            await update_wc_order_status(db, order.id, order.status)
        except Exception:
            pass
        try:
            await update_receipt_status_in_group(
                bot=bot,
                session=db,
                order=order,
                new_status=OrderStatus.SHIPPED,
                admin_name=admin_display,
            )
        except Exception:
            pass

        sent_notification = False
        if payload.notify_customer:
            sent_notification = await send_order_followup_to_customer(
                bot=bot,
                session=db,
                order_id=order.id,
                new_status=OrderStatus.SHIPPED.value,
            )

        return JSONResponse(
            {
                "success": True,
                "message": f"سفارش {order.order_number} با موفقیت فعال و تحویل داده شد ({len(created_subs)} اشتراک ثبت شد).",
                "order_number": order.order_number,
                "status": order.status,
                "delivery_type": order.delivery_type,
                "tracking_code": order.tracking_code,
                "subscriptions_count": len(created_subs),
                "notification_sent": sent_notification,
            }
        )

    # Branch 3: PROCESSING or NO_CHANGE note / family pre-assignment
    if payload.spotify_family_id is not None:
        order.spotify_family_id = payload.spotify_family_id
    if payload.delivered_credentials is not None:
        order.set_delivered_credentials(payload.delivered_credentials)

    status_changed = False
    if target_status != "NO_CHANGE" and target_status in OrderStatus.__members__:
        order.status = target_status
        status_changed = True

    await db.commit()

    if status_changed:
        try:
            await update_receipt_status_in_group(
                bot=bot,
                session=db,
                order=order,
                new_status=OrderStatus(order.status),
                admin_name=admin_display,
            )
        except Exception:
            pass

    sent_notification = False
    if payload.notify_customer and status_changed:
        sent_notification = await send_order_followup_to_customer(
            bot=bot, session=db, order_id=order.id, new_status=order.status
        )

    return JSONResponse(
        {
            "success": True,
            "message": f"اطلاعات سفارش {order.order_number} به‌روزرسانی شد.",
            "order_number": order.order_number,
            "status": order.status,
            "delivery_type": order.delivery_type,
            "tracking_code": order.tracking_code,
            "notification_sent": sent_notification,
        }
    )
