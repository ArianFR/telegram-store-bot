from typing import AsyncGenerator
from contextlib import asynccontextmanager
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

from sqlalchemy import event

# Create async engine
# sqlite requires check_same_thread=False
connect_args = {}
if "sqlite" in settings.DATABASE_URL:
    connect_args["check_same_thread"] = False
    connect_args["timeout"] = 60.0

engine_kwargs: dict = {
    "echo": False,
    "connect_args": connect_args,
    "future": True,
}
if ":memory:" not in settings.DATABASE_URL:
    engine_kwargs.update(
        {
            "pool_size": 20,
            "max_overflow": 40,
            "pool_timeout": 15,
            "pool_recycle": 1800,
        }
    )

engine = create_async_engine(settings.DATABASE_URL, **engine_kwargs)

if "sqlite" in settings.DATABASE_URL:

    @event.listens_for(engine.sync_engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=60000")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()


AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


class Base(DeclarativeBase):
    pass


_db_initialized = False


async def ensure_db_ready():
    global _db_initialized
    if not _db_initialized:
        try:
            await init_db()
            _db_initialized = True
        except Exception as e:
            import logging

            logging.getLogger("store_bot.database").warning(
                f"ensure_db_ready encountered error: {e}"
            )


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Dependency for FastAPI routes"""
    global _db_initialized
    if not _db_initialized:
        await ensure_db_ready()
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


@asynccontextmanager
async def get_session_context() -> AsyncGenerator[AsyncSession, None]:
    """Context manager for standalone jobs, bot handlers, and services"""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def init_db():
    """Create tables on startup and seed initial defaults"""
    global _db_initialized
    _db_initialized = True
    # Import all models to register with Base
    import app.models  # noqa: F401
    from app.models.family import SpotifyFamily
    from sqlalchemy.future import select

    def _run_migrations(connection):
        from sqlalchemy import inspect, text

        inspector = inspect(connection)
        existing_tables = inspector.get_table_names()

        migrations = {
            "products": [
                ("brand", "VARCHAR(128)"),
                ("tags", "VARCHAR(255)"),
                ("product_type", "VARCHAR(32) DEFAULT 'simple'"),
                ("attributes_definition", "TEXT"),
                ("custom_margin_percent", "FLOAT"),
                ("custom_fixed_fee", "BIGINT"),
                ("wholesale_price_usd", "FLOAT"),
                ("wholesale_price_irr", "BIGINT"),
                ("min_wholesale_quantity", "INTEGER DEFAULT 1"),
                ("wc_product_id", "INTEGER"),
                ("wc_sku", "VARCHAR(64)"),
                ("wc_sync_at", "DATETIME"),
                ("base_price_usd", "FLOAT"),
                ("fixed_price_irr", "BIGINT"),
                ("current_price_irr", "BIGINT DEFAULT 0"),
                ("stock_quantity", "INTEGER DEFAULT 0"),
                ("low_stock_threshold", "INTEGER DEFAULT 3"),
                ("image_url", "VARCHAR(500)"),
                ("is_active", "BOOLEAN DEFAULT 1"),
                ("is_channel_posted", "BOOLEAN DEFAULT 0"),
                ("channel_posted_at", "DATETIME"),
                ("channel_message_id", "BIGINT"),
                ("is_catalog", "BOOLEAN DEFAULT 0"),
                ("visitor_price_usd", "FLOAT"),
                ("visitor_price_irr", "BIGINT"),
                ("compare_at_price_irr", "BIGINT"),
                ("special_sale_until", "DATETIME"),
                ("sale_starts_at", "DATETIME"),
                ("service_type", "VARCHAR(32) DEFAULT 'SPOTIFY_UPGRADE'"),
                ("duration_days", "INTEGER DEFAULT 30"),
                ("requires_customer_credentials", "BOOLEAN DEFAULT 1"),
                ("auto_deliver_from_pool", "BOOLEAN DEFAULT 0"),
                ("traffic_gb", "INTEGER"),
                ("max_devices", "INTEGER DEFAULT 1"),
                ("created_at", "DATETIME DEFAULT CURRENT_TIMESTAMP"),
                ("updated_at", "DATETIME DEFAULT CURRENT_TIMESTAMP"),
            ],
            "coupons": [
                ("id", "INTEGER PRIMARY KEY"),
                ("code", "VARCHAR(32) NOT NULL UNIQUE"),
                ("discount_type", "VARCHAR(16) DEFAULT 'PERCENTAGE'"),
                ("discount_value", "FLOAT NOT NULL"),
                ("max_discount_irr", "BIGINT"),
                ("min_order_irr", "BIGINT"),
                ("usage_limit", "INTEGER"),
                ("used_count", "INTEGER DEFAULT 0"),
                ("valid_from", "DATETIME"),
                ("valid_until", "DATETIME"),
                ("is_active", "BOOLEAN DEFAULT 1"),
                ("created_at", "DATETIME DEFAULT CURRENT_TIMESTAMP"),
                ("updated_at", "DATETIME DEFAULT CURRENT_TIMESTAMP"),
            ],
            "reviews": [
                ("id", "INTEGER PRIMARY KEY"),
                ("user_id", "INTEGER NOT NULL"),
                ("product_id", "INTEGER NOT NULL"),
                ("rating", "INTEGER DEFAULT 5"),
                ("comment", "TEXT"),
                ("is_approved", "BOOLEAN DEFAULT 0"),
                ("created_at", "DATETIME DEFAULT CURRENT_TIMESTAMP"),
            ],
            "tickets": [
                ("id", "INTEGER PRIMARY KEY"),
                ("user_id", "INTEGER NOT NULL"),
                ("subject", "VARCHAR(255) NOT NULL"),
                ("status", "VARCHAR(32) DEFAULT 'OPEN'"),
                ("priority", "VARCHAR(32) DEFAULT 'MEDIUM'"),
                ("created_at", "DATETIME DEFAULT CURRENT_TIMESTAMP"),
                ("updated_at", "DATETIME DEFAULT CURRENT_TIMESTAMP"),
            ],
            "ticket_messages": [
                ("id", "INTEGER PRIMARY KEY"),
                ("ticket_id", "INTEGER NOT NULL"),
                ("sender_type", "VARCHAR(32) NOT NULL"),
                ("sender_admin_name", "VARCHAR(128)"),
                ("message", "TEXT NOT NULL"),
                ("created_at", "DATETIME DEFAULT CURRENT_TIMESTAMP"),
            ],
            "users": [
                ("wallet_balance_irr", "BIGINT DEFAULT 0"),
                ("loyalty_points", "INTEGER DEFAULT 0"),
                ("customer_type", "VARCHAR(32) DEFAULT 'RETAIL'"),
                ("user_source", "VARCHAR(32) DEFAULT 'TELEGRAM'"),
                ("referral_code", "VARCHAR(32)"),
                ("referrer_id", "INTEGER"),
                ("preferred_currency", "VARCHAR(8) DEFAULT 'IRT'"),
                ("is_blocked", "BOOLEAN DEFAULT 0"),
                ("address", "VARCHAR(500)"),
                ("postal_code", "VARCHAR(32)"),
                ("spotify_family_id", "INTEGER"),
                ("spotify_email", "VARCHAR(255)"),
                ("admin_tag", "VARCHAR(128)"),
            ],
            "orders": [
                ("total_amount_irr", "BIGINT DEFAULT 0"),
                ("items_total_irr", "BIGINT DEFAULT 0"),
                ("shipping_cost_irr", "BIGINT DEFAULT 0"),
                ("shipping_method_id", "INTEGER"),
                ("shipping_method_title", "VARCHAR(128)"),
                ("wallet_paid_amount_irr", "BIGINT DEFAULT 0"),
                ("coupon_id", "INTEGER"),
                ("coupon_code", "VARCHAR(64)"),
                ("discount_amount_irr", "BIGINT DEFAULT 0"),
                ("is_wholesale", "BOOLEAN DEFAULT 0"),
                ("is_inventory_deducted", "BOOLEAN DEFAULT 0"),
                ("currency", "VARCHAR(8) DEFAULT 'IRT'"),
                ("payment_gateway_type", "VARCHAR(32) DEFAULT 'IRANIAN_CARD'"),
                ("payment_account_identifier", "VARCHAR(255)"),
                ("total_amount_currency", "FLOAT DEFAULT 0.0"),
                ("tracking_code", "VARCHAR(128)"),
                ("shipping_full_name", "VARCHAR(128)"),
                ("shipping_phone", "VARCHAR(32)"),
                ("shipping_address", "TEXT"),
                ("shipping_postal_code", "VARCHAR(32)"),
                ("shipping_latitude", "FLOAT"),
                ("shipping_longitude", "FLOAT"),
                ("shipping_location_url", "VARCHAR(500)"),
                ("customer_notes", "TEXT"),
                ("delivery_type", "VARCHAR(32) DEFAULT 'POST'"),
                ("courier_phone", "VARCHAR(64)"),
                ("courier_name", "VARCHAR(128)"),
                ("pickup_address", "TEXT"),
                ("pickup_hours", "VARCHAR(128)"),
                ("shipping_note", "TEXT"),
                ("wc_order_id", "INTEGER"),
                ("crypto_txid", "VARCHAR(255)"),
                ("crypto_amount", "FLOAT DEFAULT 0.0"),
                ("payment_delta_irr", "BIGINT DEFAULT 0"),
                ("spotify_family_id", "INTEGER"),
                ("service_account_email", "VARCHAR(255)"),
                ("service_password_encrypted", "TEXT"),
                ("service_account_mode", "VARCHAR(32) DEFAULT 'EXISTING_ACCOUNT'"),
                ("service_region_preference", "VARCHAR(64)"),
                ("delivered_credentials_encrypted", "TEXT"),
                ("credential_issue_note", "TEXT"),
                ("subscription_expires_at", "DATETIME"),
            ],
            "product_variations": [
                ("wholesale_price_usd", "FLOAT"),
                ("wholesale_price_irr", "BIGINT"),
                ("visitor_price_usd", "FLOAT"),
                ("visitor_price_irr", "BIGINT"),
                ("min_wholesale_quantity", "INTEGER DEFAULT 1"),
                ("custom_margin_percent", "FLOAT"),
                ("custom_fixed_fee", "BIGINT"),
                ("wc_variation_id", "INTEGER"),
                ("sku", "VARCHAR(64)"),
                ("attributes_json", "TEXT"),
                ("base_price_usd", "FLOAT"),
                ("fixed_price_irr", "BIGINT"),
                ("current_price_irr", "BIGINT DEFAULT 0"),
                ("stock_quantity", "INTEGER DEFAULT 0"),
                ("duration_days", "INTEGER"),
                ("traffic_gb", "INTEGER"),
                ("is_active", "BOOLEAN DEFAULT 1"),
            ],
            "bank_cards": [
                ("gateway_type", "VARCHAR(32) DEFAULT 'IRANIAN_CARD'"),
                ("currency", "VARCHAR(8) DEFAULT 'IRT'"),
                ("instructions", "TEXT"),
                ("usage_count", "INTEGER DEFAULT 0"),
                ("last_used_at", "DATETIME"),
                ("assigned_telegram_user", "VARCHAR(128)"),
            ],
        }

        for table_name, columns in migrations.items():
            if table_name in existing_tables:
                existing_cols = {
                    col["name"] for col in inspector.get_columns(table_name)
                }
                for col_name, col_type in columns:
                    if col_name not in existing_cols:
                        try:
                            connection.execute(
                                text(
                                    f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_type}"
                                )
                            )
                        except Exception:
                            pass

        # Sanitize any NULLs in users table to prevent NoneType comparisons and template crashes
        if "users" in existing_tables:
            try:
                connection.execute(
                    text(
                        "UPDATE users SET wallet_balance_irr = 0 WHERE wallet_balance_irr IS NULL"
                    )
                )
                connection.execute(
                    text(
                        "UPDATE users SET customer_type = 'RETAIL' WHERE customer_type IS NULL"
                    )
                )
                connection.execute(
                    text(
                        "UPDATE users SET preferred_currency = 'IRT' WHERE preferred_currency IS NULL"
                    )
                )
                connection.execute(
                    text("UPDATE users SET is_blocked = 0 WHERE is_blocked IS NULL")
                )
            except Exception:
                pass

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_run_migrations)

    # Seed initial SpotiBuy payment accounts, Spotify families, and digital catalog if empty
    async with get_session_context() as session:
        # Seed default payment accounts if empty
        from app.models.card import BankCard

        card_res = await session.execute(select(BankCard))
        existing_card = card_res.scalars().first()
        if not existing_card:
            default_accounts = [
                BankCard(
                    gateway_type="IRANIAN_CARD",
                    currency="IRT",
                    card_number="6037991812345678",
                    cardholder_name="مدیریت اسپاتی‌بای",
                    bank_name="بانک ملی ایران",
                    iban="IR120170000000123456789012",
                    is_active=True,
                ),
                BankCard(
                    gateway_type="CRYPTO_WALLET",
                    currency="USD",
                    card_number="T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb",
                    cardholder_name="SpotiBuy USDT (TRC20)",
                    bank_name="USDT - TRC20",
                    instructions="پس از انتقال تتر روی شبکه TRC20، هش تراکنش (TXID) را ثبت فرمایید.",
                    is_active=True,
                ),
            ]
            session.add_all(default_accounts)
            await session.commit()

        # Seed default Spotify Family pools if empty
        fam_res = await session.execute(select(SpotifyFamily))
        if not fam_res.scalars().first():
            from datetime import datetime, timedelta, timezone

            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
            fam1 = SpotifyFamily(
                name="فمیلی ۰۱ - ترکیه (TR)",
                master_email="family01.tr@spotibuy.io",
                region="TR",
                family_address="Istiklal Cad. No:45 Beyoglu, Istanbul 34433",
                max_members=5,
                renews_at=now_utc + timedelta(days=25),
                status="ACTIVE",
                notes="فمیلی اصلی ریجن ترکیه - ظرفیت ۵ کاربر مشتری",
            )
            fam2 = SpotifyFamily(
                name="فمیلی ۰۲ - ترکیه (TR)",
                master_email="family02.tr@spotibuy.io",
                region="TR",
                family_address="Bagdat Cad. No:88 Kadikoy, Istanbul 34710",
                max_members=5,
                renews_at=now_utc + timedelta(days=28),
                status="ACTIVE",
                notes="فمیلی دوم ریجن ترکیه - ظرفیت ۵ کاربر مشتری",
            )
            session.add_all([fam1, fam2])
            await session.commit()

        # Seed SpotiBuy digital categories & plans if empty
        from app.models.product import Category, Product, Brand
        from app.services.seo import persian_slugify

        cat_res = await session.execute(select(Category))
        existing_cat = cat_res.scalars().first()
        if not existing_cat:
            c_spotify_fam = Category(
                name="🎵 اسپاتیفای پرمیوم (فمیلی)",
                description="ارتقای قانونی اکانت شخصی شما روی پلن فمیلی بدون پریدن پلی‌لیست‌ها",
                is_active=True,
            )
            c_spotify_ind = Category(
                name="🎧 اسپاتیفای پرمیوم (تکی و دونفره)",
                description="فعالسازی مستقیم Individual و Duo بدون محدودیت تغییر فمیلی ۱۲ ماهه",
                is_active=True,
            )
            c_vpn = Category(
                name="🛡️ اشتراک VPN اختصاصی پرسرعت",
                description="کانفیگ‌های پرسرعت و آی‌پی ثابت مخصوص استریم، اسپاتیفای، ترید و وب‌گردی",
                is_active=True,
            )
            c_premade = Category(
                name="⚡ اکانت آماده و تحویل آنی",
                description="اکانت‌های از پیش فعال‌شده اسپاتیفای پرمیوم با تحویل سریع",
                is_active=True,
            )

            session.add_all([c_spotify_fam, c_spotify_ind, c_vpn, c_premade])
            await session.commit()

            seed_products = [
                Product(
                    category_id=c_spotify_fam.id,
                    title="اشتراک اسپاتیفای پرمیوم ۱ ماهه (پلن Family روی اکانت شما)",
                    brand="Spotify",
                    tags="اسپاتیفای, پرمیوم, فمیلی, یک_ماهه, پرفروش",
                    service_type="SPOTIFY_UPGRADE",
                    duration_days=30,
                    requires_customer_credentials=True,
                    auto_deliver_from_pool=False,
                    max_devices=1,
                    description="فعالسازی قانونی اسپاتیفای پرمیوم روی اکانت شخصی شما از طریق عضویت در فمیلی اختصاصی اسپاتی‌بای. بدون حذف پلی‌لیست‌ها، دانلود آفلاین، کیفیت Very High (320kbps) و بدون تبلیغات.",
                    base_price_usd=1.9,
                    fixed_price_irr=169000,
                    current_price_irr=169000,
                    compare_at_price_irr=220000,
                    stock_quantity=25,
                    image_url="/static/images/spotibuy/spotify-family.svg",
                    is_active=True,
                ),
                Product(
                    category_id=c_spotify_fam.id,
                    title="اشتراک اسپاتیفای پرمیوم ۳ ماهه (پلن Family اقتصادی)",
                    brand="Spotify",
                    tags="اسپاتیفای, پرمیوم, فمیلی, سه_ماهه, اقتصادی",
                    service_type="SPOTIFY_UPGRADE",
                    duration_days=90,
                    requires_customer_credentials=True,
                    auto_deliver_from_pool=False,
                    max_devices=1,
                    description="۹۰ روز اشتراک بی‌وقفه اسپاتیفای پرمیوم روی اکانت شخصی شما با گارانتی کامل تا آخرین روز اشتراک و پشتیبانی اختصاصی.",
                    base_price_usd=4.9,
                    fixed_price_irr=449000,
                    current_price_irr=449000,
                    compare_at_price_irr=540000,
                    stock_quantity=20,
                    image_url="/static/images/spotibuy/spotify-family.svg",
                    is_active=True,
                ),
                Product(
                    category_id=c_spotify_fam.id,
                    title="اشتراک اسپاتیفای پرمیوم ۱ ساله (پلن Family VIP)",
                    brand="Spotify",
                    tags="اسپاتیفای, پرمیوم, یکساله, VIP",
                    service_type="SPOTIFY_UPGRADE",
                    duration_days=365,
                    requires_customer_credentials=True,
                    auto_deliver_from_pool=False,
                    max_devices=1,
                    description="یک سال کامل اسپاتیفای پرمیوم روی اکانت شخصی شما با بالاترین صرفه اقتصادی، ضمانت ۳۶۵ روزه و اولویت پشتیبانی VIP.",
                    base_price_usd=15.9,
                    fixed_price_irr=1490000,
                    current_price_irr=1490000,
                    compare_at_price_irr=1980000,
                    stock_quantity=15,
                    image_url="/static/images/spotibuy/spotify-family.svg",
                    is_active=True,
                ),
                Product(
                    category_id=c_spotify_ind.id,
                    title="اسپاتیفای پرمیوم Individual تک‌نفره مستقل — ۱ ماهه",
                    brand="Spotify",
                    tags="اسپاتیفای, تکی, Individual, بدون_محدودیت_فمیلی",
                    service_type="SPOTIFY_UPGRADE",
                    duration_days=30,
                    requires_customer_credentials=True,
                    auto_deliver_from_pool=False,
                    max_devices=1,
                    description="پرداخت مستقیم روی اکانت شخصی شما (پلن Individual). بهترین انتخاب برای اکانت‌هایی که در ۱۲ ماه اخیر فمیلی عوض کرده‌اند و محدودیت عضویت فمیلی دارند.",
                    base_price_usd=3.8,
                    fixed_price_irr=349000,
                    current_price_irr=349000,
                    stock_quantity=30,
                    image_url="/static/images/spotibuy/spotify-individual.svg",
                    is_active=True,
                ),
                Product(
                    category_id=c_spotify_ind.id,
                    title="اسپاتیفای پرمیوم Duo دونفره — ۱ ماهه",
                    brand="Spotify",
                    tags="اسپاتیفای, دونفره, Duo",
                    service_type="SPOTIFY_UPGRADE",
                    duration_days=30,
                    requires_customer_credentials=True,
                    auto_deliver_from_pool=False,
                    max_devices=2,
                    description="پلن رسمی Spotify Duo مناسب دو اکانت مجزا با قابلیت مدیریت دعوت‌نامه نفر دوم توسط خود شما.",
                    base_price_usd=4.9,
                    fixed_price_irr=469000,
                    current_price_irr=469000,
                    stock_quantity=15,
                    image_url="/static/images/spotibuy/spotify-duo.svg",
                    is_active=True,
                ),
                Product(
                    category_id=c_premade.id,
                    title="اکانت آماده اسپاتیفای پرمیوم ۱ ماهه (ایمیل و رمز اختصاصی)",
                    brand="Spotify",
                    tags="اکانت_آماده, تحویل_سریع, اسپاتیفای",
                    service_type="SPOTIFY_PREMADE",
                    duration_days=30,
                    requires_customer_credentials=False,
                    auto_deliver_from_pool=True,
                    max_devices=1,
                    description="اکانت کاملاً اختصاصی و از پیش پرمیوم‌شده اسپاتیفای با قابلیت تغییر رمز و مشخصات؛ بدون نیاز به داشتن اکانت قبلی.",
                    base_price_usd=1.7,
                    fixed_price_irr=155000,
                    current_price_irr=155000,
                    stock_quantity=20,
                    image_url="/static/images/spotibuy/spotify-premade.svg",
                    is_active=True,
                ),
                Product(
                    category_id=c_vpn.id,
                    title="اشتراک VPN اختصاصی V2Ray — ۵۰ گیگ ۱ ماهه (۲ کاربره)",
                    brand="SpotiVPN",
                    tags="VPN, V2Ray, پرسرعت, آیفون, اندروید",
                    service_type="VPN_ACCOUNT",
                    duration_days=30,
                    requires_customer_credentials=False,
                    auto_deliver_from_pool=True,
                    traffic_gb=50,
                    max_devices=2,
                    description="سرورهای اختصاصی اروپا با پینگ پایین، سازگار با تمام اپراتورها (همراه اول، ایرانسل، مخابرات) و سیستم‌عامل‌های iOS، اندروید، ویندوز و مک. تحویل لینک اشتراک هوشمند.",
                    base_price_usd=1.8,
                    fixed_price_irr=165000,
                    current_price_irr=165000,
                    compare_at_price_irr=199000,
                    stock_quantity=50,
                    image_url="/static/images/spotibuy/vpn-pro.svg",
                    is_active=True,
                ),
                Product(
                    category_id=c_vpn.id,
                    title="اشتراک VPN اختصاصی V2Ray — ۱۰۰ گیگ ۱ ماهه (۳ کاربره)",
                    brand="SpotiVPN",
                    tags="VPN, V2Ray, صد_گیگ, پرفروش",
                    service_type="VPN_ACCOUNT",
                    duration_days=30,
                    requires_customer_credentials=False,
                    auto_deliver_from_pool=True,
                    traffic_gb=100,
                    max_devices=3,
                    description="اشتراک پرحجم ۱۰۰ گیگابایتی مولتی‌لوکیشن (آلمان، هلند، فنلاند، ترکیه) بدون افت سرعت، ایده‌آل برای استریم موسیقی، یوتیوب 4K و کار روزمره.",
                    base_price_usd=2.8,
                    fixed_price_irr=259000,
                    current_price_irr=259000,
                    compare_at_price_irr=310000,
                    stock_quantity=50,
                    image_url="/static/images/spotibuy/vpn-pro.svg",
                    is_active=True,
                ),
                Product(
                    category_id=c_vpn.id,
                    title="اشتراک VPN آی‌پی ثابت VIP — ۳ ماهه نامحدود (۲ کاربره)",
                    brand="SpotiVPN",
                    tags="VPN, آی_پی_ثابت, سه_ماهه, VIP, نامحدود",
                    service_type="VPN_ACCOUNT",
                    duration_days=90,
                    requires_customer_credentials=False,
                    auto_deliver_from_pool=True,
                    traffic_gb=0,
                    max_devices=2,
                    description="سرویس VIP سه ماهه با آی‌پی ثابت اختصاصی، ترافیک منصفانه نامحدود و پایداری ۹۹.۹٪؛ مناسب ترید، فریلنسری و استفاده همزمان روی موبایل و دسکتاپ.",
                    base_price_usd=6.9,
                    fixed_price_irr=649000,
                    current_price_irr=649000,
                    compare_at_price_irr=780000,
                    stock_quantity=30,
                    image_url="/static/images/spotibuy/vpn-vip.svg",
                    is_active=True,
                ),
            ]
            session.add_all(seed_products)
            await session.commit()

        # Seed default digital brands if table is empty
        try:
            from app.models.product import Brand
            from app.services.seo import persian_slugify

            b_res = await session.execute(select(Brand))
            if not b_res.scalars().first():
                seed_brands = [
                    ("Spotify", "سرویس رسمی استریم موسیقی و پادکست اسپاتیفای پرمیوم"),
                    ("SpotiVPN", "زیرساخت اختصاصی سرورهای پرسرعت و آی‌پی ثابت V2Ray"),
                ]
                for b_name, b_desc in seed_brands:
                    session.add(
                        Brand(
                            name=b_name,
                            slug=persian_slugify(b_name),
                            description=b_desc,
                            is_active=True,
                            is_featured=True,
                        )
                    )
                await session.commit()
        except Exception:
            pass
