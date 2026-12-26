import enum
from datetime import datetime, timedelta, timezone
from typing import Optional
from sqlalchemy import Column, Integer, String, Text, Boolean, DateTime, ForeignKey
from sqlalchemy.orm import relationship

from app.database import Base
from app.utils.crypto_vault import encrypt_secret, decrypt_secret


class ServiceType(str, enum.Enum):
    SPOTIFY_UPGRADE = "SPOTIFY_UPGRADE"
    SPOTIFY_PREMADE = "SPOTIFY_PREMADE"
    VPN_ACCOUNT = "VPN_ACCOUNT"
    DIGITAL_LICENSE = "DIGITAL_LICENSE"

    @property
    def fa_title(self) -> str:
        titles = {
            "SPOTIFY_UPGRADE": "🎵 ارتقای اکانت شخصی اسپاتیفای",
            "SPOTIFY_PREMADE": "🎧 اکانت آماده اسپاتیفای پرمیوم",
            "VPN_ACCOUNT": "🛡️ اشتراک اختصاصی VPN",
            "DIGITAL_LICENSE": "🔑 لایسنس و اشتراک دیجیتال",
        }
        return titles.get(self.value, self.value)


class AccountCredentialMode(str, enum.Enum):
    EXISTING_ACCOUNT = "EXISTING_ACCOUNT"
    CREATE_NEW_ACCOUNT = "CREATE_NEW_ACCOUNT"
    NO_ACCOUNT_NEEDED = "NO_ACCOUNT_NEEDED"

    @property
    def fa_title(self) -> str:
        titles = {
            "EXISTING_ACCOUNT": "فعالسازی روی اکانت موجود مشتری",
            "CREATE_NEW_ACCOUNT": "ساخت اکانت جدید روی ایمیل مشتری",
            "NO_ACCOUNT_NEEDED": "تحویل مستقیم بدون نیاز به اکانت قبلی",
        }
        return titles.get(self.value, self.value)


class SubscriptionStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    EXPIRING_SOON = "EXPIRING_SOON"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"

    @property
    def fa_title(self) -> str:
        titles = {
            "ACTIVE": "🟢 فعال",
            "EXPIRING_SOON": "⏳ رو به انقضا",
            "EXPIRED": "🔴 منقضی‌شده",
            "CANCELLED": "🚫 لغوشده",
        }
        return titles.get(self.value, self.value)


class Subscription(Base):
    __tablename__ = "subscriptions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    order_id = Column(
        Integer, ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_id = Column(
        Integer, ForeignKey("products.id", ondelete="SET NULL"), nullable=True
    )
    variation_id = Column(
        Integer, ForeignKey("product_variations.id", ondelete="SET NULL"), nullable=True
    )
    spotify_family_id = Column(
        Integer,
        ForeignKey("spotify_families.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    service_type = Column(
        String(32),
        default=ServiceType.SPOTIFY_UPGRADE.value,
        nullable=False,
        index=True,
    )
    plan_title = Column(String(255), nullable=False)
    target_account_email = Column(String(255), nullable=True, index=True)
    delivered_payload_encrypted = Column(Text, nullable=True)
    activation_note = Column(Text, nullable=True)

    duration_days = Column(Integer, default=30, nullable=False)
    started_at = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        nullable=False,
    )
    expires_at = Column(DateTime, nullable=False, index=True)
    status = Column(
        String(32),
        default=SubscriptionStatus.ACTIVE.value,
        nullable=False,
        index=True,
    )

    reminded_3d = Column(Boolean, default=False, nullable=False)
    reminded_1d = Column(Boolean, default=False, nullable=False)
    expired_notified = Column(Boolean, default=False, nullable=False)

    created_at = Column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )
    updated_at = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )

    user = relationship("User", back_populates="subscriptions")
    order = relationship("Order", back_populates="subscriptions")
    product = relationship("Product")
    spotify_family = relationship("SpotifyFamily", back_populates="subscriptions")

    def set_delivered_payload(self, raw_payload: Optional[str]) -> None:
        if raw_payload is not None and str(raw_payload).strip():
            self.delivered_payload_encrypted = encrypt_secret(str(raw_payload).strip())

    @property
    def decrypted_delivered_payload(self) -> str:
        return decrypt_secret(self.delivered_payload_encrypted)

    @property
    def remaining_days(self) -> int:
        if not self.expires_at:
            return 0
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        delta = self.expires_at - now
        if delta.total_seconds() <= 0:
            return 0
        return max(1, int((delta.total_seconds() + 86399) // 86400))

    @property
    def is_expired_now(self) -> bool:
        if self.status in (
            SubscriptionStatus.EXPIRED.value,
            SubscriptionStatus.CANCELLED.value,
        ):
            return True
        if not self.expires_at:
            return False
        return self.expires_at <= datetime.now(timezone.utc).replace(tzinfo=None)

    @property
    def is_active_now(self) -> bool:
        return (
            self.status == SubscriptionStatus.ACTIVE.value and not self.is_expired_now
        )

    @property
    def is_expiring_soon(self) -> bool:
        if not self.is_active_now or not self.expires_at:
            return False
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return now < self.expires_at <= (now + timedelta(days=7))

    @property
    def progress_percent(self) -> int:
        total = max(1, self.duration_days or 30)
        rem = min(total, self.remaining_days)
        return max(0, min(100, int(round((rem / total) * 100))))

    @property
    def service_title_fa(self) -> str:
        if self.service_type in ServiceType._value2member_map_:
            return ServiceType(self.service_type).fa_title
        return self.service_type


class DigitalVaultItem(Base):
    __tablename__ = "digital_vault_items"

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(
        Integer,
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    variation_id = Column(
        Integer,
        ForeignKey("product_variations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    label = Column(String(128), nullable=True)
    secret_payload_encrypted = Column(Text, nullable=False)
    is_used = Column(Boolean, default=False, nullable=False, index=True)

    assigned_order_id = Column(
        Integer, ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    assigned_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    used_at = Column(DateTime, nullable=True)
    created_at = Column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )

    product = relationship("Product", back_populates="vault_items")

    def set_secret_payload(self, raw_payload: str) -> None:
        self.secret_payload_encrypted = encrypt_secret(raw_payload) or ""

    def set_payload(self, raw_payload: str) -> None:
        self.set_secret_payload(raw_payload)

    @property
    def decrypted_payload(self) -> str:
        return decrypt_secret(self.secret_payload_encrypted)
