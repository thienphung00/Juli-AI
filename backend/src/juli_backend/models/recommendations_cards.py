"""Module 4, Recommendations and cards tables.

Action cards, approvals, the novelty ledger, demo executions and legacy recommendations.

Split out of ``models/models.py`` (split Phase 2, P2-A1); ``models.models`` re-exports
every name, so existing imports keep working.
"""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.orm_base import Base


class ActionCard(Base):
    """Persisted Decision row from the rules pipeline — P2-B1 (#303, ADR-021)."""

    __tablename__ = "action_cards"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    workflow_key: Mapped[str] = mapped_column(String(64), nullable=False)
    #: What kind of thing this card is about (#1701, ADR-087 d.1-d.2). No card
    #: has ever carried a subject before this column existed -- the product is
    #: derived server-side at APPROVAL time (ADR-082 decision 1), not card-
    #: generation time -- so there is no real value to backfill or default new
    #: rows to. ``"unscoped"`` says exactly that: this card predates subject
    #: scoping. Real values (``"product"``, ``"order"``, ...) are #1703's to
    #: write; nothing reads this column in this slice.
    subject_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unscoped", server_default="unscoped"
    )
    #: The subject's own identifier (#1701, ADR-087 d.1-d.2). Empty string for
    #: the same "no real value exists yet" reason as ``subject_type`` --
    #: deliberately NOT a per-row invented value. Constant across every
    #: existing writer (``ActionCardsRepo.upsert`` via
    #: ``services/action_cards/persist.py``, which names neither column), which
    #: is what keeps the coexistence hazard closed: the new partial unique
    #: below reduces to exactly ``(shop_id, workflow_key)`` for every row an
    #: unmodified writer produces, the same collision the dropped
    #: ``uq_action_cards_shop_workflow`` gave it.
    subject_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=""
    )
    #: Chain position for a subject (#1701, ADR-087 d.1-d.3): revisions are
    #: chained rows (``supersedes_card_id`` below), never an in-place edit, so
    #: the prior revision's ``card_snapshot``-adjacent history is reached by
    #: reference and cannot drift. Every existing row is revision 1 -- the
    #: first and, until #1703 writes a chain, only revision any card has.
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    #: The card this row supersedes, if any (#1701, ADR-087 d.1-d.3). NULL for
    #: every existing row and for a fresh (non-chained) card; #1703's
    #: revision-chaining is the first writer. Self-referential FK, not a new
    #: table, because a revision genuinely IS an ``ActionCard`` row -- ADR-087
    #: decision 3 rejected copying the predecessor's fields forward.
    supersedes_card_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("action_cards.id"))
    priority: Mapped[int] = mapped_column(nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    recommendation_payload: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    approved_at: Mapped[datetime | None] = mapped_column()
    executed_at: Mapped[datetime | None] = mapped_column()
    outcome: Mapped[str | None] = mapped_column(Text)
    metadata_json: Mapped[str | None] = mapped_column(Text)
    # Scoring-run freshness timestamp (#715, B-3, ADR-038) — mirrors
    # GoldKpiEnvelope.computed_at / AnalyticsKpiEnvelope.computed_at so Decision
    # feed freshness reads on the same semantics as the Analytics envelope.
    # Nullable/additive: existing rows predate this column and read unchanged.
    computed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Decision emission/surfacing budget (#716, B-4, ADR-038 §6, migration 027).
    # Deliberately additive *columns* alongside the existing seller-lifecycle
    # ``status`` (active/approved/dismissed/executing) rather than new status
    # enum values — see services/action_cards/MODULE.md "Emission/surfacing
    # persistence model" for the full rationale.
    #
    # ``dismissed_at``: terminal timestamp for a seller "dismiss" action,
    # paralleling approved_at/executed_at. Used for the 7-day per-workflow
    # cooldown (services.action_cards.persist / services.action_cards.emission_budget).
    dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # ``surfaced_at``: last time services.action_cards.emission_budget selected
    # this candidate into the Demo active surfaced set. NULL means "not
    # currently surfaced" — either never evaluated yet, or suppressed (see
    # ``suppressed_reason``). Mutually exclusive with suppressed_reason after
    # each apply_emission_budget run.
    surfaced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # ``suppressed_reason``: why the emission budget did not surface this
    # candidate on its most recent evaluation — "active_cap" / "cooldown" /
    # "weekly_novelty_cap" (services.action_cards.emission_budget) — or NULL
    # when currently surfaced / not yet evaluated.
    suppressed_reason: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_action_cards_shop", "shop_id"),
        Index("ix_action_cards_shop_status", "shop_id", "status"),
        # Provisioned ahead of need (#716, B-4, ADR-038 §6) for a cooldown
        # lookup by (shop_id, workflow_key) plus terminal markers that a
        # future slice may query directly. Not exercised today:
        # apply_emission_budget's only query is
        # WHERE shop_id=:s AND status='active' (served by the
        # ix_action_cards_shop_status index above); the cooldown check
        # itself runs in Python over those already-loaded rows.
        Index(
            "ix_action_cards_shop_workflow_terminal",
            "shop_id",
            "workflow_key",
            "dismissed_at",
            "approved_at",
            "executed_at",
        ),
        # Surfacing state must be queryable separately from "all scored rows"
        # (#716, B-4).
        Index("ix_action_cards_shop_surfaced_at", "shop_id", "surfaced_at"),
        # Migration 062 (#1701, ADR-087 d.1-d.2) drops the single-key
        # ``uq_action_cards_shop_workflow`` unique in favour of two constraints
        # keyed on the full subject: a full unique over the chain (this one),
        # and a partial unique below covering only the live card per subject.
        # ``workflow_key`` stays in both keys deliberately -- ADR-087 decision
        # 2 permits two agents on the same subject under different
        # ``workflow_key``s, and a key on subject alone would forbid that.
        UniqueConstraint(
            "shop_id",
            "workflow_key",
            "subject_type",
            "subject_id",
            "revision",
            name="uq_action_cards_shop_workflow_subject_revision",
        ),
        # At most one LIVE card per subject per workflow (ADR-087 decision 2):
        # the same tuple as above, minus ``revision``, filtered to
        # ``status = 'active'``. For every row an unmodified writer produces
        # today, ``subject_type``/``subject_id`` are the same constant default
        # for every row, so this reduces to exactly the collision
        # ``uq_action_cards_shop_workflow`` used to give
        # ``(shop_id, workflow_key)`` -- the coexistence hazard this migration
        # would otherwise open stays closed.
        # ``sqlite_where`` mirrors ``postgresql_where`` so the SQLite unit-test
        # fixture builds the same *partial* index Postgres has (#1703). Without
        # it SQLite silently drops the predicate and builds a FULL unique, which
        # is strictly stronger than production: an ADR-087 revision chain --
        # two rows for one subject, at most one of them ``active`` -- is legal
        # in Postgres and rejected in the fixture. Postgres DDL is unchanged
        # (migration 062 owns it); this only stops the fixture from
        # misrepresenting the schema it stands in for.
        Index(
            "uq_action_cards_active_shop_workflow_subject",
            "shop_id",
            "workflow_key",
            "subject_type",
            "subject_id",
            unique=True,
            postgresql_where="status = 'active'",
            sqlite_where=text("status = 'active'"),
        ),
    )


class ActionCardApproval(Base):
    """Approval audit record -- who approved which `ActionCard`, when, and a
    snapshot of the card as shown (ADR-075 decision 1, #1214 / AGT-W5A-DP).

    A NEW TABLE, not additive columns on `ActionCard` -- see
    `039_run_confirmations.py`'s module docstring for the full rationale.
    In short: `ActionCard.approved_at`/`executed_at`/`dismissed_at`/
    `surfaced_at` (#716) are seller-lifecycle state on the live row, not an
    audit trail, and must not be repurposed; `card_snapshot` must survive
    the card later changing, which a column on the card itself cannot do
    (it IS the thing that changes); and `action_cards` allows only one row
    per `(shop_id, workflow_key)`, so columns there could only ever hold the
    most recent approval, not a history.

    `card_snapshot` is stored VERBATIM -- the audit is what was shown to
    the seller at approval time, mirroring `RunConfirmation.options[].
    proposed_change`'s discipline.

    This slice ships schema only -- the transactional approve-is-run-
    creation write path lands in a later W5-A slice.
    """

    __tablename__ = "action_card_approvals"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    action_card_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("action_cards.id"), nullable=False)
    approved_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(server_default=func.now())
    card_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)

    __table_args__ = (Index("ix_action_card_approvals_action_card", "action_card_id"),)


class DecisionEmissionNoveltyLedger(Base):
    """Durable weekly novelty ledger for the Decision emission budget.

    Server-side (Postgres) record of which ``workflow_key``s have already
    consumed a "new this week" novelty slot for a shop — #716 (B-4), ADR-038
    §6. Postgres is the source of truth; Redis (if ever used as a read-through
    cache in front of this) must never be the only place this state lives.
    One row per (shop_id, week_start, workflow_key) — inserted the first time
    ``services.action_cards.emission_budget.apply_emission_budget`` surfaces a
    workflow_key that has not yet been counted in the current ISO week.
    """

    __tablename__ = "decision_emission_novelty_ledger"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    # Monday (UTC date) of the ISO week this novelty slot was consumed in.
    week_start: Mapped[date] = mapped_column(Date, nullable=False)
    workflow_key: Mapped[str] = mapped_column(String(64), nullable=False)
    first_surfaced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (
        Index("ix_decision_emission_novelty_shop_week", "shop_id", "week_start"),
        UniqueConstraint(
            "shop_id",
            "week_start",
            "workflow_key",
            name="uq_decision_emission_novelty_shop_week_workflow",
        ),
    )


class DemoExecutionRecord(Base):
    """Local/demo dry-run execution record for a Decision approve (#717, B-5).

    ADR-037/ADR-038 §9: Public Mock Demo approve→execute never calls a real
    Partner write client and never uses reference-merchant credentials. This
    table is the *entire* durability boundary for that dry-run — it is
    deliberately a standalone table, not a reuse of ``tool_executions``
    (``ToolExecution``, migration 015), because ``tool_executions`` rows are
    Celery-dispatched and mean "this really called a TikTok write endpoint via
    ``services.execution.dispatch.enqueue_approved_tool``". Mixing dry-run rows
    into that table would blur a real-execution reconciliation job's view of
    "what actually still needs a Partner call" with rows that will never be
    picked up by Celery. See ``services/demo_execution/MODULE.md`` for the
    full write-up of this decision.

    Progress state machine (``status``): ``queued`` -> ``running`` -> ``done``
    — entirely local/in-process; no Celery task, no TikTok call. ``narrative_json``
    is the ordered list of ``{state, message, at}`` steps Track B UI (#600,
    execution progress card #696/#697) reads to render dry-run progress.
    """

    __tablename__ = "demo_execution_records"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    action_card_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("action_cards.id"), nullable=False)
    workflow_key: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    narrative_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_demo_execution_records_shop", "shop_id"),
        Index("ix_demo_execution_records_shop_status", "shop_id", "status"),
        Index(
            "ix_demo_execution_records_action_card",
            "shop_id",
            "action_card_id",
        ),
    )


class Recommendation(Base):
    __tablename__ = "recommendations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    recommendation_type: Mapped[str] = mapped_column(String(50), nullable=False)
    payload: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
