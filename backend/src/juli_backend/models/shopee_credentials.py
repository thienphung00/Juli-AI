"""Shopee Open Platform grants (batch 1218, SAPI-C1, migration 159; spec v3 §6.4 row 1).

One row is one shop's authorization of one Juli Shopee app (``erp`` / ``ads`` / ``ams``) in one
environment (``sandbox`` / ``live``): unique on (shop_id, app, environment). Tokens are stored
encrypted (``database.token_crypto``); ``repositories.shopee_credentials`` seals and opens them.
Tenant-direct, RLS ``shop_id = app_current_shop_id()``.

- ``status``: ``active`` | ``needs_reauth`` (Shopee refused the refresh token) | ``revoked``
  (the seller cancelled at Shopee, or disconnected in Juli). Rows are never deleted.
- ``terms_pending``: ``ams`` only; Shopee answers "agree to the AMS T&C" until the shop's main
  account joins Affiliate Marketing Solutions in Seller Centre. The grant stays ``active``.
- ``grant_expires_at``: the end of the seller's authorization (7-365 days, their choice), read
  from ``shop.get_shop_info``'s ``expire_time``; NULL while unknown (never invented).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.orm_base import Base

SHOPEE_APPS = ("erp", "ads", "ams")
GRANT_STATUSES = ("active", "needs_reauth", "revoked")
ENVIRONMENTS = ("sandbox", "live")


class ShopeeCredential(Base):
    __tablename__ = "shopee_credentials"
    __table_args__ = (
        UniqueConstraint("shop_id", "app", "environment", name="uq_shopee_credentials_grant"),
        CheckConstraint("app IN ('erp', 'ads', 'ams')", name="ck_shopee_credentials_app"),
        CheckConstraint(
            "status IN ('active', 'needs_reauth', 'revoked')", name="ck_shopee_credentials_status"
        ),
        CheckConstraint(
            "environment IN ('sandbox', 'live')", name="ck_shopee_credentials_environment"
        ),
        CheckConstraint(
            "app = 'ams' OR NOT terms_pending", name="ck_shopee_credentials_terms_ams_only"
        ),
        {
            # the exact COMMENT migration 159 sets, so autogenerate sees no drift
            "comment": "grain: one shop x Juli Shopee app (erp/ads/ams) x environment; "
            "tokens encrypted; never read by credential_refresh_beat"
        },
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), index=True)
    business_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("businesses.id"), nullable=True
    )
    app: Mapped[str] = mapped_column(String(8))
    terms_pending: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    shopee_shop_id: Mapped[int] = mapped_column(BigInteger)
    main_account_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    merchant_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    #: encrypted (``token_crypto``)
    access_token: Mapped[str] = mapped_column(Text)
    #: encrypted; single use at Shopee: every refresh stores the new one
    refresh_token: Mapped[str] = mapped_column(Text)
    access_expires_at: Mapped[datetime] = mapped_column()
    grant_expires_at: Mapped[datetime | None] = mapped_column(nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    environment: Mapped[str] = mapped_column(String(8))
    last_refreshed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
