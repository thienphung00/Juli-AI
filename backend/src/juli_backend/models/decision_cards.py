"""The one card table, the one plan state table and the read switch (ETL-R5, spec v10 §6.4
L4 / L5a), migration 169.

Four tenant-direct tables (``shop_id``, RLS by ``app_current_shop_id()``), each with
``business_id`` (D684 rule 5). ``juli_backend.domains.decisions.writer`` is the one writer of
the first three, ``domains.decisions.backfill`` of the switch.

- ``decision_cards``: one row per card. The id is the card id ``shop_proposals`` and
  ``action_cards`` share (the legacy mirror until R6 drops them), so ``card_events`` keeps
  working. Card key (D690): ``shop_id + platform + level + item_id + metric``; at most one
  open ``key_enforced`` card per key (D714: only the bottleneck engine's cards are
  enforced; backfilled, queued reco-engine, manual and Chat cards are not). Status is one
  column, the ten statuses of ``domains.decisions.states``; the quá hạn / closed lifecycle
  markers are typed columns.
  The ``action_cards`` fields a Shopee card uses fold in (``workflow_key``, ``priority``,
  ``title`` and the card metadata as ``meta``).
- ``decision_plans`` / ``decision_plan_cards``: the Shopee plan and its cards
  (``shop_reco_plans`` / ``shop_reco_plan_cards``, Q273); ``card_id`` is the decision card.
- ``decision_read_switches``: the shop reads ``decision_cards`` (one row per shop, set by the
  backfill only, after matching counts; GAP-decision-read-switch).

``platform`` admits ``tiktok`` but nothing writes a TikTok row in W5 (D395 fence).
Timestamps naive UTC.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.models.ingest import JSONBType
from juli_backend.orm_base import Base

#: the status values of ``domains.decisions.states`` (kept literal here: models import no domain)
STATUSES: tuple[str, ...] = (
    "draft",
    "sent",
    "approved",
    "rejected",
    "changes_requested",
    "executed",
    "measured",
    "withdrawn",
    "superseded",
    "planned",
)
OPEN_STATUSES: tuple[str, ...] = (
    "draft",
    "sent",
    "changes_requested",
    "planned",
    "approved",
    "executed",
)
ORIGINS: tuple[str, ...] = ("engine", "manual", "chat")
LEVELS: tuple[str, ...] = ("shop", "product")
PLATFORMS: tuple[str, ...] = ("tiktok", "shopee")
PLAN_STATUSES: tuple[str, ...] = ("draft", "confirmed", "executed", "cancelled")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


class DecisionCard(Base):
    """One decision card (L4)."""

    __tablename__ = "decision_cards"
    __table_args__ = (
        CheckConstraint(f"platform IN ({_in(PLATFORMS)})", name="ck_decision_cards_platform"),
        CheckConstraint(f"level IN ({_in(LEVELS)})", name="ck_decision_cards_level"),
        CheckConstraint(
            "(level = 'product') = (item_id IS NOT NULL)", name="ck_decision_cards_item"
        ),
        CheckConstraint(f"origin IN ({_in(ORIGINS)})", name="ck_decision_cards_origin"),
        CheckConstraint(f"status IN ({_in(STATUSES)})", name="ck_decision_cards_status"),
        CheckConstraint(
            "NOT key_enforced OR (origin = 'engine' AND metric IS NOT NULL)",
            name="ck_decision_cards_key_enforced",
        ),
        Index("ix_decision_cards_shop_status", "shop_id", "status"),
        Index("ix_decision_cards_shop_item_queue", "shop_id", "item_id", "product_queue"),
        Index(
            "uq_decision_cards_shop_code",
            "shop_id",
            "code",
            unique=True,
            postgresql_where=text("code IS NOT NULL"),
            sqlite_where=text("code IS NOT NULL"),
        ),
        Index(
            "uq_decision_cards_open_engine_key",
            "shop_id",
            "platform",
            "level",
            text("(COALESCE(item_id, ''))"),
            "metric",
            unique=True,
            postgresql_where=text(
                "key_enforced AND metric IS NOT NULL AND closed_at IS NULL "
                f"AND status IN ({_in(OPEN_STATUSES)})"
            ),
            sqlite_where=text(
                "key_enforced AND metric IS NOT NULL AND closed_at IS NULL "
                f"AND status IN ({_in(OPEN_STATUSES)})"
            ),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    business_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("businesses.id"), nullable=True
    )
    platform: Mapped[str] = mapped_column(String(16))
    level: Mapped[str] = mapped_column(String(8))
    item_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: the registry metric id the card moves (``card.metric.key``); None when it names none
    metric: Mapped[str | None] = mapped_column(String(64), nullable=True)
    origin: Mapped[str] = mapped_column(String(16))
    #: D714: the D690 key index binds this card (set only by ``writer.create_bottleneck_card``)
    key_enforced: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    status: Mapped[str] = mapped_column(String(24))
    # --- the change (``shop_proposals``) -------------------------------------------------
    cycle: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(24))
    subject_type: Mapped[str] = mapped_column(String(16))
    subject_label: Mapped[str] = mapped_column(String(255))
    change_before: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    change_after: Mapped[dict[str, Any]] = mapped_column(JSONBType)
    reason: Mapped[str] = mapped_column(Text)
    planned_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    revision: Mapped[int] = mapped_column(SmallInteger, default=1, server_default="1")
    #: the card this one replaces (a plain id: the replaced card may predate the backfill)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    lever_plan_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    proposed_by_staff_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(nullable=True)
    code: Mapped[str | None] = mapped_column(String(24), nullable=True)
    product_queue: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    # --- folded from ``action_cards`` (D708 ask 1) ----------------------------------------
    workflow_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    priority: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    # --- lifecycle markers (``lifecycle.py``: quá hạn / closed; withdrawn reason) ----------
    withdrawn_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    overdue_since: Mapped[date | None] = mapped_column(Date, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    closed_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DecisionPlan(Base):
    """One plan (L5a): the Shopee plan's state (``shop_reco_plans``)."""

    __tablename__ = "decision_plans"
    __table_args__ = (
        CheckConstraint(f"status IN ({_in(PLAN_STATUSES)})", name="ck_decision_plans_status"),
        Index("ix_decision_plans_shop_status", "shop_id", "status"),
        Index(
            "uq_decision_plans_shop_code",
            "shop_id",
            "code",
            unique=True,
            postgresql_where=text("code IS NOT NULL"),
            sqlite_where=text("code IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    business_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("businesses.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16))
    code: Mapped[str | None] = mapped_column(String(24), nullable=True)
    as_of: Mapped[date | None] = mapped_column(Date, nullable=True)
    window_days: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    product_windows: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    planned_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_by: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    confirmed_by: Mapped[dict[str, Any] | None] = mapped_column(JSONBType, nullable=True)
    acknowledged_breaches: Mapped[dict[str, Any] | None] = mapped_column(JSONBType, nullable=True)
    cut_measurements: Mapped[list[Any] | None] = mapped_column(JSONBType, nullable=True)
    aggregate: Mapped[dict[str, Any] | None] = mapped_column(JSONBType, nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
    confirmed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(nullable=True)


class DecisionPlanCard(Base):
    """A card in a plan (``shop_reco_plan_cards``)."""

    __tablename__ = "decision_plan_cards"
    __table_args__ = (
        Index(
            "uq_decision_plan_cards_open",
            "plan_id",
            "card_id",
            unique=True,
            postgresql_where=text("removed_at IS NULL"),
            sqlite_where=text("removed_at IS NULL"),
        ),
        Index("ix_decision_plan_cards_shop_card", "shop_id", "card_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    business_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("businesses.id"), nullable=True
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("decision_plans.id"))
    card_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("decision_cards.id"))
    chosen_version: Mapped[int] = mapped_column(SmallInteger, default=1, server_default="1")
    inputs: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    prior_status: Mapped[str] = mapped_column(String(24))
    position: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    added_by: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    acknowledged_breaches: Mapped[dict[str, Any] | None] = mapped_column(JSONBType, nullable=True)
    added_at: Mapped[datetime] = mapped_column(server_default=func.now())
    removed_at: Mapped[datetime | None] = mapped_column(nullable=True)


class DecisionReadSwitch(Base):
    """A shop reads ``decision_cards`` (GAP-decision-read-switch, Q278 answer A).

    One row per shop, written only by ``domains.decisions.backfill.backfill_shop`` after a
    complete run whose ``decision_cards`` per status equal the shop's ``shop_proposals`` per
    status (``by_status``, ``cards``). Never set by hand; no row: the legacy read."""

    __tablename__ = "decision_read_switches"

    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), primary_key=True)
    business_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("businesses.id"), nullable=True
    )
    switched_at: Mapped[datetime] = mapped_column()
    cards: Mapped[int] = mapped_column(Integer)
    by_status: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
