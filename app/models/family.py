from datetime import datetime, timedelta, timezone
from typing import Optional
from sqlalchemy import Column, Integer, BigInteger, String, Text, DateTime
from sqlalchemy.orm import relationship

from app.database import Base
from app.utils.crypto_vault import encrypt_secret, decrypt_secret, mask_secret


REGION_LABELS_FA = {
    "TR": "🇹🇷 ترکیه (Turkey)",
    "IN": "🇮🇳 هند (India)",
    "PK": "🇵🇰 پاکستان (Pakistan)",
    "NG": "🇳🇬 نیجریه (Nigeria)",
    "EG": "🇪🇬 مصر (Egypt)",
    "US": "🇺🇸 آمریکا (USA)",
    "UK": "🇬🇧 انگلستان (UK)",
    "DE": "🇩🇪 آلمان (Germany)",
    "NL": "🇳🇱 هلند (Netherlands)",
    "BR": "🇧🇷 برزیل (Brazil)",
    "AE": "🇦🇪 امارات (UAE)",
}


class SpotifyFamily(Base):
    __tablename__ = "spotify_families"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(128), unique=True, nullable=False, index=True)
    master_email = Column(String(255), nullable=False, index=True)
    master_password_encrypted = Column(Text, nullable=True)
    region = Column(String(32), default="TR", nullable=False)
    family_address = Column(Text, nullable=True)
    invite_link = Column(String(500), nullable=True)

    max_members = Column(Integer, default=5, nullable=False)
    renews_at = Column(DateTime, nullable=True)
    monthly_cost_irr = Column(BigInteger, default=0, nullable=False)
    status = Column(
        String(32), default="ACTIVE", nullable=False
    )  # ACTIVE, SUSPENDED, ARCHIVED
    notes = Column(Text, nullable=True)

    created_at = Column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )
    updated_at = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )

    members = relationship("User", back_populates="spotify_family")
    orders = relationship("Order", back_populates="spotify_family")
    subscriptions = relationship("Subscription", back_populates="spotify_family")

    def set_master_password(self, raw_password: Optional[str]) -> None:
        if raw_password is not None and str(raw_password).strip():
            self.master_password_encrypted = encrypt_secret(str(raw_password).strip())

    @property
    def decrypted_master_password(self) -> str:
        return decrypt_secret(self.master_password_encrypted)

    @property
    def masked_master_password(self) -> str:
        return mask_secret(self.master_password_encrypted)

    @property
    def region_label_fa(self) -> str:
        code = (self.region or "TR").upper()
        return REGION_LABELS_FA.get(code, code)

    @property
    def members_count(self) -> int:
        try:
            return len(self.members or [])
        except Exception:
            return 0

    @property
    def occupied_slots(self) -> int:
        return self.members_count

    @property
    def free_slots(self) -> int:
        cap = max(1, self.max_members or 5)
        return max(0, cap - self.members_count)

    @property
    def is_full(self) -> bool:
        return self.free_slots <= 0

    @property
    def occupancy_percent(self) -> int:
        cap = max(1, self.max_members or 5)
        return min(100, int(round((self.members_count / cap) * 100)))

    @property
    def is_master_expiring_soon(self) -> bool:
        if not self.renews_at:
            return False
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return now <= self.renews_at <= (now + timedelta(days=5))

    @property
    def is_master_overdue(self) -> bool:
        if not self.renews_at:
            return False
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return self.renews_at < now

    @property
    def status_title_fa(self) -> str:
        if self.status == "SUSPENDED":
            return "⛔ تعلیق / نیازمند بررسی"
        if self.status == "ARCHIVED":
            return "📦 بایگانی‌شده"
        if self.is_full:
            return "🔴 تکمیل ظرفیت"
        return "🟢 فعال و دارای ظرفیت"

    def __repr__(self) -> str:
        return f"<SpotifyFamily(id={self.id}, name='{self.name}', region='{self.region}', max={self.max_members})>"
