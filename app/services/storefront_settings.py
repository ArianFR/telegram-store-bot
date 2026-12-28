import logging
from typing import Dict, Any, Optional
from sqlalchemy.future import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.setting import AppSetting
from app.services.cache import cache_get, cache_set, cache_delete

logger = logging.getLogger("store_bot.storefront_settings")

CACHE_KEY_STOREFRONT = "storefront_dynamic_settings"


def normalize_telegram_support_id(raw: Optional[str]) -> str:
    """
    Normalize a Telegram support handle or numeric user ID.
    Accepts: '@handle', 'handle', 'https://t.me/handle', 't.me/handle',
    'tg://resolve?domain=handle', 'tg://user?id=123456', or '123456'.
    Returns '' if empty, pure digits for numeric ID, or '@handle' for username.
    """
    if raw is None:
        return ""
    val = str(raw).strip()
    if not val:
        return ""
    lower = val.lower()
    if lower.startswith("tg://user?id="):
        uid = val.split("=", 1)[1].split("&", 1)[0].strip()
        return uid if uid.isdigit() else ""
    if lower.startswith("tg://resolve?domain="):
        val = val.split("=", 1)[1].split("&", 1)[0].strip()
    else:
        for prefix in ("https://t.me/", "http://t.me/", "t.me/", "https://telegram.me/", "http://telegram.me/", "telegram.me/"):
            if lower.startswith(prefix):
                val = val[len(prefix):]
                break
        val = val.split("?", 1)[0].split("#", 1)[0].strip().strip("/")
    if not val:
        return ""
    if val.isdigit():
        return val
    handle = val.lstrip("@").strip()
    if not handle:
        return ""
    if handle.lower() in {
        "your_support",
        "yoursupport",
        "your_support_id",
        "supportadmin",
        "admin_support",
        "example",
        "changeme",
    }:
        return ""
    return f"@{handle}"


def resolve_telegram_support_url(
    raw: Optional[str], fallback_bot_username: Optional[str] = None
) -> str:
    """Resolve a Telegram support handle/ID to a clickable URL."""
    norm = normalize_telegram_support_id(raw)
    if norm:
        if norm.isdigit():
            return f"tg://user?id={norm}"
        return f"https://t.me/{norm.lstrip('@')}"
    if fallback_bot_username:
        fb = str(fallback_bot_username).strip().lstrip("@")
        if fb:
            return f"https://t.me/{fb}"
    return ""


async def get_effective_telegram_support(db: AsyncSession) -> str:
    """Return normalized Telegram support handle/ID from DB (or env fallback)."""
    sf_cfg = await get_storefront_settings(db)
    raw = sf_cfg.get("telegram_support") or getattr(settings, "TELEGRAM_SUPPORT", "")
    return normalize_telegram_support_id(raw)


DEFAULT_STOREFRONT_CONFIG: Dict[str, str] = {
    # Brand & Identity (100% Variable)
    "store_name": getattr(settings, "STORE_NAME", "SpotiBuy | اسپاتی‌بای")
    or "SpotiBuy | اسپاتی‌بای",
    "store_slogan": getattr(
        settings,
        "STORE_SLOGAN",
        "مرجع تخصصی پرمیوم کردن اکانت اسپاتیفای و خرید اشتراک VPN پرسرعت",
    ),
    "store_description": getattr(
        settings,
        "STORE_DESCRIPTION",
        "فعالسازی قانونی اسپاتیفای پرمیوم روی اکانت شخصی شما (Individual, Duo, Family) و خرید اشتراک VPN اختصاصی با تحویل سریع و گارانتی کامل",
    ),
    "store_keywords": getattr(
        settings,
        "STORE_KEYWORDS",
        "خرید اسپاتیفای پرمیوم, پرمیوم کردن اکانت اسپاتیفای, اسپاتیفای فمیلی, خرید VPN, اشتراک V2Ray, SpotiBuy",
    ),
    "store_phone": getattr(settings, "STORE_PHONE", ""),
    "store_address": getattr(
        settings, "STORE_ADDRESS", "سرویس آنلاین تحویل و فعالسازی دیجیتال"
    ),
    "store_hours": "",
    "store_logo_url": getattr(settings, "STORE_LOGO_URL", ""),
    "store_favicon_url": getattr(settings, "STORE_FAVICON_URL", ""),
    "brand_logo_icon": getattr(settings, "STORE_BRAND_ICON", "🎧"),
    "store_theme_color": getattr(settings, "STORE_THEME_COLOR", "#1DB954"),
    "telegram_channel": getattr(settings, "TELEGRAM_CHANNEL", ""),
    "telegram_support": getattr(settings, "TELEGRAM_SUPPORT", ""),
    "instagram_id": getattr(settings, "INSTAGRAM_ID", ""),
    "storefront_domain": getattr(settings, "STOREFRONT_DOMAIN", "") or "",
    "storefront_url": getattr(settings, "STOREFRONT_URL", "") or "",
    # Currency
    "currency": getattr(settings, "STORE_CURRENCY", "IRT"),
    "currency_symbol": getattr(settings, "STORE_CURRENCY_SYMBOL", "تومان"),
    # Telegram Bot
    "bot_welcome_message": getattr(settings, "BOT_WELCOME_MESSAGE", ""),
    # Hero Banner
    "hero_badge": "🎧 فعالسازی قانونی اسپاتیفای پرمیوم + VPN اختصاصی",
    "hero_title": "پرمیوم‌سازی اکانت شخصی اسپاتیفای و اشتراک VPN پرسرعت",
    "hero_subtitle": "بدون حذف پلی‌لیست‌ها • گارانتی کامل تا آخرین روز اشتراک • تحویل آنی کانفیگ VPN",
    "hero_cta_primary_text": "🎧 مشاهده پلن‌ها و خرید اشتراک",
    "hero_cta_primary_link": "/products",
    "hero_cta_secondary_text": "🛡️ پرفروش‌ترین اشتراک‌های VPN",
    "hero_cta_secondary_link": "/products?sort=popular",
    "hero_image_url": "",
    # Top Announcement Bar
    "announcement_enabled": "true",
    "announcement_text": "⚡ تحویل آنی اشتراک VPN از مخزن هوشمند • فعالسازی اسپاتیفای پرمیوم روی اکانت شخصی شما با ضمانت کامل",
    "announcement_link": "",
    # Flash Sale / Limited-Time Special Offer (فروش ویژه و حراج زمان‌دار)
    "flash_sale_enabled": "true",
    "flash_sale_title": "تخفیف‌های شگفت‌انگیز اشتراک‌ها 🔥",
    "flash_sale_subtitle": "پکیج‌های ویژه اسپاتیفای و کانفیگ VPN با ظرفیت محدود تا پایان زمان جشنواره",
    "flash_sale_end_time": "2026-12-31T23:59:59",
    "flash_sale_discount_label": "تا ۳۰٪ تخفیف",
    "flash_sale_badge": "پیشنهاد ویژه",
    # Sale Launch Countdown (شمارنده شروع فروش)
    "countdown_enabled": "false",
    "countdown_title": "شمارنده شروع جشنواره جدید ⏳",
    "countdown_target_time": "2026-12-31T20:00:00",
    "countdown_badge": "به زودی",
    # Value Props / Features
    "feature_1_title": "پرمیوم روی اکانت شخصی شما",
    "feature_1_desc": "تمامی پلی‌لیست‌ها، لایک‌ها و تاریخچه اکانت اسپاتیفای شما کاملاً حفظ می‌شود",
    "feature_2_title": "تحویل آنی اشتراک‌های VPN",
    "feature_2_desc": "ارسال خودکار کانفیگ اختصاصی در تلگرام و پنل کاربری بلافاصله پس از تایید پرداخت",
    "feature_3_title": "گارانتی کامل و یادآور تمدید",
    "feature_3_desc": "پشتیبانی ۲۴ ساعته در طول دوره اشتراک و یادآوری هوشمند پیش از تاریخ انقضا",
    "feature_4_title": "مدیریت فمیلی‌ها و تمدید یکپارچه",
    "feature_4_desc": "تمدید بی‌وقفه روی همان ایمیل قبلی و پرداخت کارت‌به‌کارت، کیف پول یا تتر",
    # Footer
    "footer_about_text": "اسپاتی‌بای مرجع تخصصی ارتقای قانونی اکانت اسپاتیفای پرمیوم و عرضه اشتراک‌های پرسرعت VPN با تحویل خودکار، رمزنگاری اطلاعات و پشتیبانی ۲۴ ساعته است.",
    "footer_copyright": "تمامی حقوق مادی و معنوی برای اسپاتی‌بای (SpotiBuy) محفوظ است.",
    # Trust Badges & Enamad
    "trust_badges_enabled": "false",
    "trust_badges_title": "نماد اعتماد و مجوزها",
    "enamad_code": "",
    "samandehi_code": "",
    "custom_trust_html": "",
    "trust_security_text": "",
}

_memory_sf_cache: Optional[Dict[str, str]] = None


async def get_storefront_settings(db: AsyncSession) -> Dict[str, str]:
    """
    Fetches all customizable storefront settings from database.
    Falls back to cached values or defaults.
    """
    global _memory_sf_cache
    if _memory_sf_cache is not None:
        return _memory_sf_cache

    cached = await cache_get(CACHE_KEY_STOREFRONT)
    if cached and isinstance(cached, dict):
        _memory_sf_cache = cached
        return cached

    result: Dict[str, str] = dict(DEFAULT_STOREFRONT_CONFIG)

    try:
        keys_to_fetch = list(DEFAULT_STOREFRONT_CONFIG.keys())
        q = await db.execute(
            select(AppSetting).where(AppSetting.key.in_(keys_to_fetch))
        )
        rows = q.scalars().all()
        for r in rows:
            if r.value is not None:
                result[r.key] = r.value
    except Exception as e:
        logger.warning(f"Could not load storefront settings from DB: {e}")

    _memory_sf_cache = result
    await cache_set(CACHE_KEY_STOREFRONT, result, expire=600)
    return result


async def update_storefront_settings(
    db: AsyncSession, data: Dict[str, Any]
) -> Dict[str, str]:
    """
    Updates customizable storefront settings in the database.
    Clears cache immediately.
    """
    global _memory_sf_cache
    for key, val in data.items():
        if key in DEFAULT_STOREFRONT_CONFIG:
            if key == "telegram_support":
                clean_val = normalize_telegram_support_id(val)
            else:
                clean_val = str(val).strip() if val is not None else ""
            res = await db.execute(select(AppSetting).where(AppSetting.key == key))
            item = res.scalar_one_or_none()
            if not item:
                item = AppSetting(
                    key=key,
                    value=clean_val,
                    description="Storefront Customization Setting",
                )
                db.add(item)
            else:
                item.value = clean_val

    await db.commit()
    _memory_sf_cache = None
    await cache_delete(CACHE_KEY_STOREFRONT)
    await cache_delete("webapp_bootstrap_global")

    # Sync runtime settings attributes for immediate effect across services
    if "storefront_domain" in data:
        settings.STOREFRONT_DOMAIN = str(data["storefront_domain"]).strip()
    if "storefront_url" in data:
        settings.STOREFRONT_URL = str(data["storefront_url"]).strip()
    if "store_name" in data:
        settings.STORE_NAME = str(data["store_name"]).strip()
    if "store_description" in data:
        settings.STORE_DESCRIPTION = str(data["store_description"]).strip()
    if "store_phone" in data:
        settings.STORE_PHONE = str(data["store_phone"]).strip()
    if "store_address" in data:
        settings.STORE_ADDRESS = str(data["store_address"]).strip()
    if "telegram_support" in data:
        settings.TELEGRAM_SUPPORT = normalize_telegram_support_id(
            data["telegram_support"]
        )

    return await get_storefront_settings(db)


async def get_storefront_setting(
    db: AsyncSession, key: str, default: Any = None
) -> Any:
    """Convenience helper to fetch a single storefront setting value"""
    cfg = await get_storefront_settings(db)
    return cfg.get(key, default)
