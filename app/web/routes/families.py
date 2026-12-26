import html
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import jdatetime
from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import desc
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.bot.bot_instance import bot
from app.database import get_db
from app.models.admin_user import AdminUser
from app.models.family import REGION_LABELS_FA, SpotifyFamily
from app.models.subscription import SubscriptionStatus
from app.models.user import User
from app.services.excel_exporter import export_families_to_excel
from app.web.auth import require_permission

logger = logging.getLogger("store_bot.routes.families")
router = APIRouter()

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


class AssignUserFamilyRequest(BaseModel):
    user_id: int
    spotify_email: Optional[str] = None
    force: bool = False


class MessageFamilyMembersRequest(BaseModel):
    message: str


def _parse_renewal_date(raw_date: Optional[str]) -> Optional[datetime]:
    if not raw_date or not str(raw_date).strip():
        return None
    val = str(raw_date).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(val, fmt)
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(val)
    except Exception:
        return None


@router.get("/families", response_class=HTMLResponse)
async def families_list_page(
    request: Request,
    region: Optional[str] = None,
    status_filter: Optional[str] = None,
    admin: AdminUser = Depends(require_permission("families")),
    db: AsyncSession = Depends(get_db),
):
    """Spotify Family Pools & Customer Slot Categorization Console."""
    query = (
        select(SpotifyFamily)
        .options(selectinload(SpotifyFamily.members).selectinload(User.subscriptions))
        .order_by(SpotifyFamily.id.asc())
    )
    if region and region.strip():
        query = query.where(SpotifyFamily.region == region.strip().upper())
    if status_filter and status_filter.strip():
        query = query.where(SpotifyFamily.status == status_filter.strip().upper())

    res = await db.execute(query)
    families = res.scalars().all()

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    total_families = len(families)
    total_slots = 0
    occupied_slots = 0
    expired_occupying_slots = 0
    expiring_masters_count = 0

    family_cards = []
    for fam in families:
        cap = max(1, fam.max_members or 5)
        members_list = fam.members or []
        if fam.status == "ACTIVE":
            total_slots += cap
            occupied_slots += len(members_list)
        if fam.is_master_expiring_soon or fam.is_master_overdue:
            expiring_masters_count += 1

        member_rows = []
        for m in members_list:
            sp_subs = [
                s
                for s in (m.subscriptions or [])
                if s.service_type in ("SPOTIFY_UPGRADE", "SPOTIFY_PREMADE")
            ]
            latest_sub = (
                sorted(sp_subs, key=lambda x: x.expires_at or now, reverse=True)[0]
                if sp_subs
                else None
            )
            is_sub_expired = bool(
                latest_sub
                and (
                    latest_sub.status == SubscriptionStatus.EXPIRED.value
                    or (latest_sub.expires_at and latest_sub.expires_at <= now)
                )
            )
            if is_sub_expired:
                expired_occupying_slots += 1

            exp_fa = "—"
            if latest_sub and latest_sub.expires_at:
                try:
                    exp_fa = jdatetime.datetime.fromgregorian(
                        datetime=latest_sub.expires_at
                    ).strftime("%Y/%m/%d")
                except Exception:
                    exp_fa = latest_sub.expires_at.strftime("%Y/%m/%d")

            member_rows.append(
                {
                    "user": m,
                    "latest_sub": latest_sub,
                    "is_sub_expired": is_sub_expired,
                    "remaining_days": latest_sub.remaining_days if latest_sub else None,
                    "exp_fa": exp_fa,
                }
            )

        renews_fa = "تنظیم نشده"
        renews_iso = ""
        if fam.renews_at:
            renews_iso = fam.renews_at.strftime("%Y-%m-%d")
            try:
                renews_fa = jdatetime.datetime.fromgregorian(
                    datetime=fam.renews_at
                ).strftime("%Y/%m/%d")
            except Exception:
                renews_fa = renews_iso

        family_cards.append(
            {
                "family": fam,
                "members": member_rows,
                "renews_fa": renews_fa,
                "renews_iso": renews_iso,
            }
        )

    free_slots = max(0, total_slots - occupied_slots)

    # Fetch candidate users (without family or all recent) for quick assignment modal
    users_res = await db.execute(select(User).order_by(desc(User.id)).limit(200))
    all_users = users_res.scalars().all()

    return templates.TemplateResponse(
        request=request,
        name="families.html",
        context={
            "active_page": "families",
            "current_admin": admin,
            "family_cards": family_cards,
            "regions": REGION_LABELS_FA,
            "region_filter": region or "",
            "status_filter": status_filter or "",
            "total_families": total_families,
            "total_slots": total_slots,
            "occupied_slots": occupied_slots,
            "free_slots": free_slots,
            "expired_occupying_slots": expired_occupying_slots,
            "expiring_masters_count": expiring_masters_count,
            "all_users": all_users,
            "msg": request.query_params.get("msg"),
            "error": request.query_params.get("error"),
        },
    )


@router.get("/families/export")
async def export_families_excel_route(
    admin: AdminUser = Depends(require_permission("families")),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(
        select(SpotifyFamily)
        .options(selectinload(SpotifyFamily.members))
        .order_by(SpotifyFamily.id.asc())
    )
    families = res.scalars().all()
    excel_bytes = export_families_to_excel(families)
    filename = f"spotify_families_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    return Response(
        content=excel_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.post("/families/add")
async def add_spotify_family(
    name: str = Form(...),
    master_email: str = Form(...),
    master_password: Optional[str] = Form(None),
    region: str = Form("TR"),
    family_address: Optional[str] = Form(None),
    invite_link: Optional[str] = Form(None),
    max_members: int = Form(5),
    renews_at: Optional[str] = Form(None),
    monthly_cost_irr: int = Form(0),
    notes: Optional[str] = Form(None),
    admin: AdminUser = Depends(require_permission("families")),
    db: AsyncSession = Depends(get_db),
):
    clean_name = name.strip()
    clean_email = master_email.strip()
    if not clean_name or not clean_email:
        return RedirectResponse(
            "/admin/families?error=نام فمیلی و ایمیل اکانت مادر الزامی است.",
            status_code=status.HTTP_302_FOUND,
        )

    existing = (
        await db.execute(select(SpotifyFamily).where(SpotifyFamily.name == clean_name))
    ).scalar_one_or_none()
    if existing:
        return RedirectResponse(
            "/admin/families?error=فمیلی با این نام قبلاً ثبت شده است.",
            status_code=status.HTTP_302_FOUND,
        )

    parsed_renew = _parse_renewal_date(renews_at) or (
        datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=30)
    )
    fam = SpotifyFamily(
        name=clean_name,
        master_email=clean_email,
        region=(region or "TR").strip().upper(),
        family_address=family_address.strip() if family_address else None,
        invite_link=invite_link.strip() if invite_link else None,
        max_members=max(1, min(10, int(max_members or 5))),
        renews_at=parsed_renew,
        monthly_cost_irr=max(0, int(monthly_cost_irr or 0)),
        status="ACTIVE",
        notes=notes.strip() if notes else None,
    )
    if master_password and master_password.strip():
        fam.set_master_password(master_password.strip())

    db.add(fam)
    await db.commit()
    return RedirectResponse(
        "/admin/families?msg=فمیلی جدید اسپاتیفای با موفقیت اضافه شد.",
        status_code=status.HTTP_302_FOUND,
    )


@router.post("/families/{family_id}/edit")
async def edit_spotify_family(
    family_id: int,
    name: str = Form(...),
    master_email: str = Form(...),
    master_password: Optional[str] = Form(None),
    region: str = Form("TR"),
    family_address: Optional[str] = Form(None),
    invite_link: Optional[str] = Form(None),
    max_members: int = Form(5),
    renews_at: Optional[str] = Form(None),
    monthly_cost_irr: int = Form(0),
    family_status: str = Form("ACTIVE"),
    notes: Optional[str] = Form(None),
    admin: AdminUser = Depends(require_permission("families")),
    db: AsyncSession = Depends(get_db),
):
    fam = await db.get(SpotifyFamily, family_id)
    if not fam:
        return RedirectResponse(
            "/admin/families?error=فمیلی یافت نشد.",
            status_code=status.HTTP_302_FOUND,
        )

    fam.name = name.strip()
    fam.master_email = master_email.strip()
    if master_password and master_password.strip():
        fam.set_master_password(master_password.strip())
    fam.region = (region or "TR").strip().upper()
    fam.family_address = family_address.strip() if family_address else None
    fam.invite_link = invite_link.strip() if invite_link else None
    fam.max_members = max(1, min(10, int(max_members or 5)))
    parsed_renew = _parse_renewal_date(renews_at)
    if parsed_renew:
        fam.renews_at = parsed_renew
    fam.monthly_cost_irr = max(0, int(monthly_cost_irr or 0))
    if family_status in ("ACTIVE", "SUSPENDED", "ARCHIVED"):
        fam.status = family_status
    fam.notes = notes.strip() if notes else None

    await db.commit()
    return RedirectResponse(
        "/admin/families?msg=مشخصات فمیلی بروزرسانی شد.",
        status_code=status.HTTP_302_FOUND,
    )


@router.post("/families/{family_id}/delete")
async def delete_spotify_family(
    family_id: int,
    admin: AdminUser = Depends(require_permission("families")),
    db: AsyncSession = Depends(get_db),
):
    fam = await db.get(SpotifyFamily, family_id)
    if fam:
        await db.delete(fam)
        await db.commit()
    return RedirectResponse(
        "/admin/families?msg=فمیلی حذف شد و اسلات مشتریان آزاد گردید.",
        status_code=status.HTTP_302_FOUND,
    )


@router.get("/api/families/{family_id}/credentials")
async def api_get_family_credentials(
    family_id: int,
    admin: AdminUser = Depends(require_permission("families")),
    db: AsyncSession = Depends(get_db),
):
    """Securely reveal master credentials and family address for authorized admin."""
    fam = await db.get(SpotifyFamily, family_id)
    if not fam:
        raise HTTPException(status_code=404, detail="فمیلی یافت نشد")

    return JSONResponse(
        {
            "success": True,
            "id": fam.id,
            "name": fam.name,
            "master_email": fam.master_email,
            "master_password": fam.decrypted_master_password,
            "region": fam.region,
            "family_address": fam.family_address or "",
            "invite_link": fam.invite_link or "",
            "renews_at": fam.renews_at.strftime("%Y-%m-%d") if fam.renews_at else "",
            "monthly_cost_irr": fam.monthly_cost_irr or 0,
            "max_members": fam.max_members or 5,
            "status": fam.status,
            "notes": fam.notes or "",
        }
    )


@router.post("/api/families/{family_id}/assign-user")
async def api_assign_user_to_family(
    family_id: int,
    payload: AssignUserFamilyRequest,
    admin: AdminUser = Depends(require_permission("families")),
    db: AsyncSession = Depends(get_db),
):
    fam_res = await db.execute(
        select(SpotifyFamily)
        .options(selectinload(SpotifyFamily.members))
        .where(SpotifyFamily.id == family_id)
    )
    fam = fam_res.scalar_one_or_none()
    if not fam:
        raise HTTPException(status_code=404, detail="فمیلی یافت نشد")

    user = await db.get(User, payload.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="کاربر یافت نشد")

    already_member = user.spotify_family_id == fam.id
    if not already_member and fam.free_slots <= 0 and not payload.force:
        raise HTTPException(
            status_code=400,
            detail=f"ظرفیت «{fam.name}» تکمیل است ({fam.members_count}/{fam.max_members}).",
        )

    user.spotify_family_id = fam.id
    if payload.spotify_email and payload.spotify_email.strip():
        user.spotify_email = payload.spotify_email.strip()
    await db.commit()

    return JSONResponse(
        {
            "success": True,
            "message": f"مشتری با موفقیت به «{fam.name}» اختصاص یافت.",
            "family_id": fam.id,
        }
    )


@router.post("/api/families/{family_id}/remove-user/{user_id}")
async def api_remove_user_from_family(
    family_id: int,
    user_id: int,
    admin: AdminUser = Depends(require_permission("families")),
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="کاربر یافت نشد")

    if user.spotify_family_id == family_id:
        user.spotify_family_id = None
        await db.commit()

    return JSONResponse(
        {"success": True, "message": "کاربر از فمیلی خارج و اسلات آزاد شد."}
    )


@router.post("/api/families/{family_id}/message-members")
async def api_message_family_members(
    family_id: int,
    payload: MessageFamilyMembersRequest,
    admin: AdminUser = Depends(require_permission("families")),
    db: AsyncSession = Depends(get_db),
):
    clean_msg = (payload.message or "").strip()
    if not clean_msg:
        raise HTTPException(status_code=400, detail="متن پیام نمی‌تواند خالی باشد")

    fam_res = await db.execute(
        select(SpotifyFamily)
        .options(selectinload(SpotifyFamily.members))
        .where(SpotifyFamily.id == family_id)
    )
    fam = fam_res.scalar_one_or_none()
    if not fam:
        raise HTTPException(status_code=404, detail="فمیلی یافت نشد")

    members = [m for m in (fam.members or []) if m.telegram_id and m.telegram_id > 0]
    if not members:
        raise HTTPException(
            status_code=404, detail="هیچ عضو دارای شناسه تلگرام در این فمیلی یافت نشد."
        )

    sent_cnt = 0
    failed_cnt = 0
    safe_body = html.escape(clean_msg)
    full_msg = (
        f"🎧 <b>اطلاعیه اختصاصی اعضای «{html.escape(fam.name)}»</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{safe_body}"
    )
    for m in members:
        try:
            await bot.send_message(
                chat_id=m.telegram_id, text=full_msg, parse_mode="HTML"
            )
            sent_cnt += 1
        except Exception:
            failed_cnt += 1

    return JSONResponse(
        {
            "success": True,
            "sent_count": sent_cnt,
            "failed_count": failed_cnt,
            "message": f"پیام به {sent_cnt} عضو فمیلی ارسال شد (ناموفق: {failed_cnt}).",
        }
    )
