"""Module 1, Platform kernel: users, shops and shop membership.

Split out of ``models/models.py`` (split Phase 2, P2-A1); ``models.models`` re-exports
every name, so existing imports keep working.
"""

import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from juli_backend.orm_base import Base

if TYPE_CHECKING:
    from juli_backend.models.tiktok import TikTokCredential


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # NULLABLE ON PURPOSE (#1972, migration 064). The column predates Google
    # sign-in -- it was the identity field of a phone/OTP flow, so it was NOT
    # NULL. When Google sign-in was layered on (#1906) nothing supplied a
    # phone, and first-sighting provisioning satisfied the constraint by
    # INVENTING one derived from the caller's UUID: a number that is not the
    # seller's, is indistinguishable from a real one by shape, and occupies a
    # UNIQUE slot a real number could later collide with. "No phone on file"
    # is a real state and the column now says so. Every reader must treat NULL
    # as "we do not have a way to call this seller" -- never as a value to dial,
    # export, or match on. `tests/unit/test_users_phone_is_never_fabricated.py`
    # holds that line.
    phone: Mapped[str | None] = mapped_column(String(20), unique=True, nullable=True)
    # The verified Google address from the Supabase JWT (#1973, migration 065).
    # NOT UNIQUE, deliberately: `users.id` is the Supabase `sub`, and a seller
    # who deletes and re-creates their Supabase account arrives with a NEW sub
    # and the SAME address. A unique index would turn that into an IntegrityError
    # inside the authentication path -- a seller locked out of their own account
    # by a constraint defending an invariant nothing needs yet. 320 is RFC 5321's
    # maximum address length.
    email: Mapped[str | None] = mapped_column(String(320))
    display_name: Mapped[str | None] = mapped_column(String(100))
    #: D25.6 (migration 083): when the seller accepted staff access "to support and
    #: operate the service" on the connect-shop screen.
    staff_access_consent_at: Mapped[datetime | None] = mapped_column(nullable=True)
    #: D68.6 (migration 094): the seller's opt-outs and the case-study opt-in
    #: (Cài đặt → Quyền riêng tư). Off by default; the case study is opt-in.
    marketing_opt_out: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    ad_measurement_opt_out: Mapped[bool] = mapped_column(
        default=False, server_default=text("false")
    )
    case_study_opt_in: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    #: D68.4 / D68.8: the date of the legal text accepted, when, and the separate
    #: acceptance of the liability clause (Điều 11).
    terms_date_accepted: Mapped[date | None] = mapped_column(Date, nullable=True)
    terms_accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    liability_clause_accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: D68.10: set = deletion requested; the nightly purge deletes the account at
    #: this instant. Shop sync stops while it is set (``enumerate_pollable_shops``).
    deletion_scheduled_for: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    shops: Mapped[list["Shop"]] = relationship(back_populates="owner")


class Shop(Base):
    __tablename__ = "shops"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    shop_name: Mapped[str] = mapped_column(String(200), nullable=False)
    tiktok_shop_id: Mapped[str | None] = mapped_column(String(100), unique=True)
    #: P68 (E11, migration 102): TikTok's NUMERIC shop id -- the ``id`` Get Authorized
    #: Shops returns beside ``cipher``, and the ``shop_id`` every webhook carries.
    #: ``tiktok_shop_id`` above is the connect flow's identifier, which no webhook
    #: names. Filled on connect / reconnect and lazily by the poll.
    tiktok_numeric_shop_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: D31 (migration 088): the marketplace this Juli shop is. Every shop before
    #: 088 is TikTok; a Shopee shop has no TikTok credential and is fed only by
    #: the ingest gateway (``/v1/ingest/shopee/...``) until Shopee OAuth exists.
    platform: Mapped[str] = mapped_column(String(16), default="tiktok", server_default="tiktok")
    #: The Seller Centre shop id, when known (the extension reports it at pairing).
    shopee_shop_id: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    is_active: Mapped[bool] = mapped_column(default=True)
    #: P101 W1 (migration 130): the seller business this shop belongs to (one per shop). Access is
    #: membership of that business or a ``shop_members`` row (``services/businesses``). NULL only
    #: before the automatic backfill (``services/businesses/backfill.py``) reaches it, or on SQLite.
    business_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("businesses.id"), nullable=True
    )
    #: P101 W1 (migration 130): ``real`` | ``sandbox`` (Juli's own TikTok sandbox shop) |
    #: ``sample`` (synthetic reviewer shop). What a shop IS, read from the row, never an id list.
    kind: Mapped[str] = mapped_column(String(16), default="real", server_default="real")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    owner: Mapped["User"] = relationship(back_populates="shops")
    credentials: Mapped[list["TikTokCredential"]] = relationship(back_populates="shop")

    __table_args__ = (
        Index("ix_shops_user_id", "user_id"),
        Index(
            "uq_shops_tiktok_numeric_shop_id",
            "tiktok_numeric_shop_id",
            unique=True,
            postgresql_where=text("tiktok_numeric_shop_id IS NOT NULL"),
            sqlite_where=text("tiktok_numeric_shop_id IS NOT NULL"),
        ),
        CheckConstraint("platform IN ('tiktok', 'shopee')", name="ck_shops_platform"),
        CheckConstraint("kind IN ('real', 'sandbox', 'sample')", name="ck_shops_kind"),
        Index("ix_shops_business_id", "business_id"),
    )


class ShopMember(Base):
    """P93 (migration 121): a seller person who may act on a shop.

    Every member has the same role. ``shops.user_id`` stays the shop's primary contact (the
    scope Ops and the workers use); *access* is this table: an active row (``removed_at`` NULL),
    or -- for a shop that has none of its own rows for that owner -- ``shops.user_id`` itself (see
    ``services/shop_team.py``). Only Juli Ops adds (invite) and removes (soft delete).
    """

    __tablename__ = "shop_members"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("shops.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    #: The e-mail the person signed in with, lower-cased at the time they joined.
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    added_at: Mapped[datetime] = mapped_column(server_default=func.now())
    added_via: Mapped[str] = mapped_column(String(16), nullable=False)
    added_by_staff: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ops_staff.id"), nullable=True
    )
    invite_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ops_shop_invites.id"), nullable=True
    )
    removed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    removed_by_staff: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ops_staff.id"), nullable=True
    )

    __table_args__ = (
        Index(
            "uq_shop_members_active",
            "shop_id",
            "user_id",
            unique=True,
            postgresql_where=text("removed_at IS NULL"),
            sqlite_where=text("removed_at IS NULL"),
        ),
        Index("ix_shop_members_user", "user_id", "shop_id"),
        CheckConstraint(
            "added_via IN ('owner', 'invite', 'backfill')", name="ck_shop_members_added_via"
        ),
    )
