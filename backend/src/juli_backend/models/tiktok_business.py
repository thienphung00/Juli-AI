"""TikTok Business API storage (batch 1211, TBA-D1, migration 153).

Three tenant-direct tables (``shop_id``, RLS by ``app_current_shop_id()``):

- ``tiktok_business_grants`` -- one Business app authorization a Juli shop uses. ``kind``
  ``advertiser`` is long-term: ``refresh_token`` and both expiries stay NULL. ``kind``
  ``account_holder`` has a 1-day access token and a rotating 1-year refresh token. Tokens are
  stored encrypted; ``repositories.tiktok_business`` seals and opens them. The Shop app's
  ``credential_refresh_beat`` never reads this table (that is why it is not
  ``tiktok_credentials``).
- ``tiktok_ads_links`` -- the advertiser account that serves a shop (one row per shop and
  advertiser; ``unlinked_at`` ends it, rows are never deleted).
- ``tiktok_ads_campaigns`` -- campaign config and status as the Business API reports it.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.orm_base import Base

GRANT_KINDS = ("advertiser", "account_holder")
GRANT_STATUSES = ("active", "revoked", "needs_reauth")
TIKTOK_AD_TYPES = ("gmv_max_product", "gmv_max_live", "auction")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


class TikTokBusinessGrant(Base):
    __tablename__ = "tiktok_business_grants"
    __table_args__ = (
        CheckConstraint(f"kind IN ({_in(GRANT_KINDS)})", name="ck_tiktok_business_grants_kind"),
        CheckConstraint(
            f"status IN ({_in(GRANT_STATUSES)})", name="ck_tiktok_business_grants_status"
        ),
        CheckConstraint(
            "kind = 'advertiser' OR open_id IS NOT NULL",
            name="ck_tiktok_business_grants_holder_open_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    #: encrypted (``token_crypto``)
    access_token: Mapped[str] = mapped_column(Text)
    #: encrypted; NULL for an advertiser grant (long-term token, no refresh)
    refresh_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(nullable=True)
    refresh_token_expires_at: Mapped[datetime | None] = mapped_column(nullable=True)
    scopes: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    authorized_by_user_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    #: the TikTok account (account_holder only)
    open_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class TikTokAdsLink(Base):
    __tablename__ = "tiktok_ads_links"
    __table_args__ = (
        UniqueConstraint("shop_id", "advertiser_id", name="uq_tiktok_ads_links_shop_advertiser"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    grant_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tiktok_business_grants.id", ondelete="SET NULL"), nullable=True
    )
    advertiser_id: Mapped[str] = mapped_column(String(64))
    #: not unique until the PLATFORM probe confirms store_code matches the Juli shop (M163)
    store_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    store_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bc_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_gmv_max_exclusive: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: ``auto`` or the linking user's id
    linked_by: Mapped[str] = mapped_column(String(64))
    linked_at: Mapped[datetime] = mapped_column(server_default=func.now())
    unlinked_at: Mapped[datetime | None] = mapped_column(nullable=True)


class TikTokAdsCampaign(Base):
    __tablename__ = "tiktok_ads_campaigns"
    __table_args__ = (
        UniqueConstraint(
            "shop_id", "advertiser_id", "campaign_id", name="uq_tiktok_ads_campaigns_key"
        ),
        CheckConstraint(
            f"ad_type IN ({_in(TIKTOK_AD_TYPES)})", name="ck_tiktok_ads_campaigns_ad_type"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    grant_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tiktok_business_grants.id", ondelete="SET NULL"), nullable=True
    )
    advertiser_id: Mapped[str] = mapped_column(String(64))
    campaign_id: Mapped[str] = mapped_column(String(64))
    ad_type: Mapped[str] = mapped_column(String(32))
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    daily_budget: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    roas_target: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
