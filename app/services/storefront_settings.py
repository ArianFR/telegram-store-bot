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
    "store_name": getattr(settings, "STORE_NAME", "Global Store") or "Global Store",
    "store_slogan": getattr(
        settings, "STORE_SLOGAN", "100% Authenticity Guaranteed • Fast Worldwide Shipping"
    ),
    "store_description": getattr(
        settings,
        "STORE_DESCRIPTION",
        "Premier international storefront offering premium goods with authenticity warranty and rapid delivery",
    ),
    "store_keywords": getattr(
        settings,
        "STORE_KEYWORDS",
        "online store, global shopping, telegram shop, fast shipping, crypto ecommerce",
    ),
    "store_phone": getattr(settings, "STORE_PHONE", "+1 (800) 555-0199"),
    "store_address": getattr(settings, "STORE_ADDRESS", "100 Innovation Blvd, Suite 400"),
    "store_hours": getattr(
        settings, "STORE_HOURS", "Mon - Sat: 9:00 AM - 9:00 PM • Sun: 10:00 AM - 5:00 PM UTC"
    ),
    "store_logo_url": getattr(settings, "STORE_LOGO_URL", ""),
    "store_favicon_url": getattr(settings, "STORE_FAVICON_URL", ""),
    "brand_logo_icon": getattr(settings, "STORE_BRAND_ICON", "🛍️"),
    "store_theme_color": getattr(settings, "STORE_THEME_COLOR", "#f59e0b"),
    "telegram_channel": getattr(settings, "TELEGRAM_CHANNEL", ""),
    "telegram_support": getattr(settings, "TELEGRAM_SUPPORT", ""),
    "instagram_id": getattr(settings, "INSTAGRAM_ID", ""),
    "storefront_domain": getattr(settings, "STOREFRONT_DOMAIN", "") or "",
    "storefront_url": getattr(settings, "STOREFRONT_URL", "") or "",
    # Currency
    "currency": getattr(settings, "STORE_CURRENCY", "USD"),
    "currency_symbol": getattr(settings, "STORE_CURRENCY_SYMBOL", "$"),
    # Telegram Bot
    "bot_welcome_message": getattr(settings, "BOT_WELCOME_MESSAGE", ""),
    # Hero Banner
    "hero_badge": "✨ Exclusive Seasonal Offers & Deals",
    "hero_title": "Top Selections with Guaranteed Quality",
    "hero_subtitle": "Extensive catalog, rapid international shipping, and 100% verified authentic orders",
    "hero_cta_primary_text": "🛍 Browse Catalog",
    "hero_cta_primary_link": "/products",
    "hero_cta_secondary_text": "🔥 Best Sellers",
    "hero_cta_secondary_link": "/products?sort=popular",
    "hero_image_url": "",
    # Top Announcement Bar
    "announcement_enabled": "true",
    "announcement_text": "✨ Certified 100% genuine products • Fast worldwide dispatch with insured shipping",
    "announcement_link": "",
    # Flash Sale / Limited-Time Special Offer (فروش ویژه و حراج زمان‌دار)
    "flash_sale_enabled": "true",
    "flash_sale_title": "حراج شگفت‌انگیز و تخفیف‌های ویژه 🔥",
    "flash_sale_subtitle": "تخفیف‌های استثنایی و محدود با ظرفیت ویژه تا پایان زمان حراج",
    "flash_sale_end_time": "2026-10-15T23:59:59",
    "flash_sale_discount_label": "تا ۵۰٪ تخفیف",
    "flash_sale_badge": "فروش ویژه",
    # Sale Launch Countdown (شمارنده شروع فروش)
    "countdown_enabled": "true",
    "countdown_title": "شمارنده شروع فروش بزرگ فصل ⏳",
    "countdown_target_time": "2026-10-12T20:00:00",
    "countdown_badge": "به زودی",
    # Value Props / Features
    "feature_1_title": "100% Authentic Guarantee",
    "feature_1_desc": "Certified genuine products with sealed manufacturer packaging",
    "feature_2_title": "Express Global Delivery",
    "feature_2_desc": "Tracked courier and express dispatch with end-to-end status updates",
    "feature_3_title": "24/7 Dedicated Support",
    "feature_3_desc": "Expert shopping advice and rapid assistance via Telegram & web",
    "feature_4_title": "Secure Global Payments",
    "feature_4_desc": "Multi-currency and crypto checkout with instant automated confirmation",
    # Footer
    "footer_about_text": "Our international storefront provides premium goods with authenticity warranty, competitive rates, and swift worldwide delivery.",
    "footer_copyright": "All rights reserved.",
    # Trust Badges & Certifications
    "trust_badges_enabled": "false",
    "trust_badges_title": "Trust & Security Certifications",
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
