"""Module 6, Juli chat and agent tables.

Workflow runs, their events, confirmations, tool executions and outcomes.

Split out of ``models/models.py`` (split Phase 2, P2-A1); ``models.models`` re-exports
every name, so existing imports keep working.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.orm_base import Base


def _default_workflow_run_subject_ref(context: Any) -> str:
    """Client-side default for ``WorkflowRun.subject_ref`` (#1701, ADR-087 d.1).

    Every current writer of a new row knows only a product, via ``product_id``
    -- there is no repository wrapping this construction, so a Postgres
    ``server_default`` cannot help (it cannot copy another column's value).
    This mirrors that exact behaviour for a caller that omits ``subject_ref``:
    the run's own ``product_id``, stringified, the same rule migration 062 uses
    to backfill every pre-existing row.

    Raises loudly, rather than writing the literal string ``"None"``, when a
    caller also passes ``product_id=None`` without supplying ``subject_ref``
    itself -- a non-product subject (e.g. a ``dispatch_window``) has no
    product to fall back to and must name its own subject explicitly.
    """
    product_id = context.get_current_parameters().get("product_id")
    if product_id is None:
        raise ValueError(
            "WorkflowRun.subject_ref has no default for a NULL product_id -- "
            "pass subject_ref explicitly for a non-product subject"
        )
    return str(product_id)


#: ``workflow_runs.write_mode`` (fast track P61-B, migration 097): the run's
#: writes went to the seller's own shop (``live``) or to the sandbox merchant
#: (``simulated``). The migration pins the same two values in its CHECK.
WRITE_MODE_LIVE = "live"


WRITE_MODE_SIMULATED = "simulated"


WRITE_MODES: tuple[str, ...] = (WRITE_MODE_LIVE, WRITE_MODE_SIMULATED)


class WorkflowRun(Base):
    """Agent execution-loop run record — WorkflowRunner's persisted run, P1
    (ADR-073 decisions 1, 2 and 4; #1117 / AGT-W3A).

    ``state`` is the JSONB blob that stands in for the deferred P-CS chat
    store (conversation window, iteration count, pending confirmation, basis
    snapshots — ADR-073 decision 1/5); the runner that reads/writes it lands
    in a later slice, not this one.

    ``status``/``stop_reason`` mirror the vocabulary in
    ``services/agent/status.py`` (``WorkflowRunStatus``/``StopReason``)
    but are stored as plain check-constrained strings rather than a native DB
    enum — the same choice ``impact_readings.kind``/``confidence`` made
    (migration 033) so a future vocabulary addition is an additive migration,
    not an ``ALTER TYPE``. The check constraints are the DB-level backstop;
    the Python vocabulary module is the source of truth other code imports.

    ``started_at``/``completed_at``/``waiting_approval_since``/
    ``running_seconds_elapsed`` exist so later slices can implement the
    wall-clock timeout (300s of *running* time only, per ADR-073 decision 2 —
    the clock pauses while ``waiting_approval``) and the 4h
    ``confirmation_expired`` reaper check (ADR-074 amendment) without a
    further migration. This slice does not write the accounting logic itself.
    ``waiting_external_since``/``external_wait_reason`` (migration 073, issue
    #1706) are the same pair of facts for the OTHER kind of pause: a run
    suspended on the world rather than on a person, judged against its own
    workflow's ``external_wait_timeout_h``. The running clock pauses there
    identically.

    Only one active run per subject is allowed structurally via the partial
    unique index below, scoped to ``status IN ('queued', 'running',
    'waiting_approval', 'waiting_external')`` — ADR-073 decision 4, the guard
    against a second Juli-initiated run racing the same subject. #1706 added
    the fourth status to that scope: a run waiting on the world still holds
    its subject.
    """

    __tablename__ = "workflow_runs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    #: Nullable as of migration 062 (#1701, ADR-087 d.1-d.2): a run's subject is no
    #: longer necessarily a product -- ``subject_type``/``subject_ref`` below carry
    #: that generally. Every CURRENT writer (``approval.py``'s
    #: ``approve_action_card``, the only production constructor of a new row) still
    #: always supplies it -- this widening changes nothing about who writes what.
    product_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("products.id"))
    #: Which playbook this run is executing (#1701, ADR-087 d.1). Defaulted, both
    #: client- and server-side, to the one key ``playbooks/__init__.py::
    #: get_registered_playbooks`` returns today (``optimize_product_2``) so every
    #: existing call site -- none of which passes this column -- keeps compiling
    #: and keeps inserting the value it always implicitly meant. Nothing reads
    #: this column in this slice; #1702 is the first reader.
    workflow_key: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="optimize_product_2",
        server_default="optimize_product_2",
    )
    #: What kind of thing this run is about (#1701, ADR-087 d.1). Defaulted to
    #: ``"product"`` -- the only subject kind any run has ever had -- for the same
    #: compatibility reason as ``workflow_key``. A future non-product run (e.g. a
    #: ``dispatch_window``) must pass this explicitly; nothing in this slice does.
    subject_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="product", server_default="product"
    )
    #: The subject's own identifier, as text so a non-product subject (which may
    #: carry no single UUID primary key) can be represented the same way a product
    #: is (#1701, ADR-087 d.1). No server-side default is possible here -- the
    #: correct value is per-row (this row's own ``product_id``), which a constant
    #: ``DEFAULT`` clause cannot express. ``_default_workflow_run_subject_ref``
    #: supplies it client-side for exactly the callers that still only know
    #: ``product_id``; a caller binding a non-product subject must pass this
    #: explicitly (see that function's docstring for the loud failure otherwise).
    subject_ref: Mapped[str] = mapped_column(
        String(64), nullable=False, default=_default_workflow_run_subject_ref
    )
    state: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    stop_reason: Mapped[str | None] = mapped_column(String(32))
    prompt_version: Mapped[str] = mapped_column(String(255), nullable=False)
    prompt_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    waiting_approval_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: When this run entered ``waiting_external`` (migration 073, issue #1706,
    #: ADR-091 d.4). The exact counterpart of ``waiting_approval_since``, and
    #: deliberately NOT the same column: the reaper measures an external wait
    #: against ``TerminationPolicy.external_wait_timeout_h`` while it measures
    #: an approval wait against ``approval_timeout_h``, and one column would
    #: make a run that had paused for a seller *and then* for a supplier
    #: judged from the wrong instant. Nullable, no backfill -- a run that has
    #: never waited externally has no such instant, and inventing one would be
    #: false data. Written by ``JsonbConversationStore.persist`` at the same
    #: place it stamps ``waiting_approval_since``.
    waiting_external_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The named condition this run is waiting on the world for (migration
    #: 073, issue #1706): the discount window closing, the supplier
    #: delivering. Carried on ``RunState.external_wait_reason`` through the
    #: state blob and copied here by ``JsonbConversationStore.persist`` so
    #: #1708's webhook dispatcher can match a signal to the one waiting run in
    #: SQL rather than by scanning JSONB. Nullable, no backfill; String(64)
    #: matches ``subject_ref``'s width, and the condition is a short key, not
    #: prose.
    external_wait_reason: Mapped[str | None] = mapped_column(String(64))
    running_seconds_elapsed: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    #: Outcome fact, not a status field (migration 037, issue #1220,
    #: ADR-073 decision 2): whether every operation named by the active
    #: `Playbook`'s `TerminationPolicy.required_steps` completed
    #: successfully during this run -- the "did the job" signal feeding the
    #: execution-quality metric. Nullable, default NULL ("not yet
    #: determined") -- distinct from `False` ("determined: not all
    #: required steps completed"). Never drives `status`/`stop_reason`: a
    #: `final_response` (or any other terminal stop_reason) with this
    #: `False` is honest data, not a synthetic failure. Written by
    #: `WorkflowRunner` (via `ConversationStore.persist`) and the reaper
    #: (`_ReaperEventSink.emit`) at every terminal exit, alongside
    #: `status`/`stop_reason` -- never a second, independent write path.
    required_steps_completed: Mapped[bool | None] = mapped_column(Boolean)
    #: The ActionCard whose approval created this run (migration 040, issue
    #: #1269, ADR-082 decision 6): ADR-075 decision 1 has always specified
    #: "INSERT the `workflow_run` (FK to the card)", but #1214 shipped no
    #: link in either direction. Nullable, no backfill -- runs created
    #: before this column existed have no card, and inventing one would be
    #: false data. Nothing writes this column yet; #1222's approve
    #: transaction is the first writer.
    action_card_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("action_cards.id"))
    #: Fast track P8-C (migration 078, ADR-109 d.9): set on a "Hoàn tác" run --
    #: the finished run whose writes this run restores. NULL for every other run.
    #: A revert run is itself never reverted (``services/run_changes``).
    reverts_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_runs.id"))
    #: Per-run rollup (issue #1653, W8-A / P10-1): token counts summed from all
    #: `AssistantTurn.usage` records returned by `LLMService.complete()` calls
    #: during this run. Nullable, no backfill — runs pre-dating this feature stay
    #: NULL. Populated at every terminal exit by `WorkflowRunner` and persisted via
    #: `ConversationStore.persist()`.
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    #: Per-run cost in USD, computed from the rate in force for that run
    #: (`PRICE_TABLE_USD_PER_MILLION_TOKENS` in `services/agent/llm/config.py`),
    #: stamped at run time, never retroactively updated. Uses Numeric(10,6) scale
    #: for sub-cent precision on small LLM calls. Nullable, no backfill.
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(precision=10, scale=6))
    #: Wall-clock duration in milliseconds from run start to terminal event
    #: (or pause). Includes approval-wait time. Across pause/resume, durations
    #: accumulate from the original started_at. Nullable, no backfill.
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    #: Count of tool calls dispatched to `ToolExecutor.execute` during this run.
    #: A no-op run records 0. Nullable, no backfill.
    tool_call_count: Mapped[int | None] = mapped_column(Integer)
    #: rows_affected = number of ledger-recorded successful WRITE tool executions
    #: in this run (one `tool_executions` row each). A no-op run records 0.
    #: Nullable, no backfill.
    rows_affected: Mapped[int | None] = mapped_column(Integer)
    #: Fast track P61-B (migration 097, D71.2): where this run's writes went --
    #: ``live`` (the seller's own shop, through the ADR-085 production write
    #: path) or ``simulated`` (the sandbox merchant). Stamped when the run's write
    #: resources are built. NULL = constructed before 097 (no backfill: the fact
    #: is recorded, never inferred). A ``simulated`` run is never presented as a
    #: change on the seller's shop and is never measured as one.
    write_mode: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_workflow_runs_shop", "shop_id"),
        Index("ix_workflow_runs_action_card", "action_card_id"),
        # Re-keyed from (shop_id, product_id) by migration 062 (#1701,
        # ADR-087 d.1-d.2): a run's subject is now (subject_type, subject_ref),
        # and workflow_key joins the key so two DIFFERENT workflows on the SAME
        # product do not collide here -- that cross-workflow lock is #1710's
        # named refusal inside the approve transaction, deliberately not this
        # index (ADR-087 decision 2). The index KEEPS its name: #1703 and #1706
        # already refer to "uq_workflow_runs_active_shop_product (re-keyed by
        # #1701)".
        #
        # #1706 WIDENED the predicate to include waiting_external, in migration
        # 073, and that is a deliberate decision rather than a follow-on edit.
        # "Active" here means "still holds its subject". A run suspended on a
        # supplier delivery for two days holds its subject exactly as a run
        # suspended on a seller for four hours does; leaving the new status out
        # would have let a second run start on a subject a live run still owns,
        # and would have quietly undermined #1710's cross-workflow subject lock
        # before it was written. The widening cannot collide with existing
        # data: no row can carry the new status until the code that writes it
        # ships in the same commit.
        Index(
            "uq_workflow_runs_active_shop_product",
            "shop_id",
            "workflow_key",
            "subject_type",
            "subject_ref",
            unique=True,
            postgresql_where=(
                "status IN ('queued', 'running', 'waiting_approval', 'waiting_external')"
            ),
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'waiting_approval', 'waiting_external', "
            "'completed', 'cancelled', 'timed_out', 'failed')",
            name="ck_workflow_runs_status",
        ),
        CheckConstraint(
            "stop_reason IS NULL OR stop_reason IN ("
            "'final_response', 'confirmation_declined', 'paused_for_confirmation', "
            "'cancelled_by_seller', 'confirmation_expired', 'confirmation_diverged', "
            "'prompt_version_unrecoverable', "
            "'iteration_cap_exceeded', "
            "'wall_clock_timeout', 'tool_error_unrecoverable', 'llm_error', "
            "'concurrency_conflict', 'output_validation_failed', 'worker_lost', "
            "'concluded_without_changes', 'required_steps_unfulfilled', "
            "'paused_for_external_wait', 'external_wait_expired')",
            name="ck_workflow_runs_stop_reason",
        ),
        CheckConstraint(
            "write_mode IS NULL OR write_mode IN ('live', 'simulated')",
            name="ck_workflow_runs_write_mode",
        ),
    )


class WorkflowRunEvent(Base):
    """Append-only event-log row for a `workflow_runs` row — the Postgres
    replay authority ADR-074 decision 1 establishes (#1125 / AGT-W3B):
    anything a client sees on the SSE stream must exist as a row here
    first, Redis (a later slice) only makes it fast.

    Mirrors the Pydantic envelope in ``services/agent/events/envelope.py``
    field-for-field (``workflow_run_id``, ``sequence_number``,
    ``event_type``, ``timestamp``, ``payload``, ``v``) plus the ORM-only
    surrogate primary key ``id``. ``sequence_number`` is minted by the
    ``WorkflowRunner`` (a later slice) from its run-state blob, never by
    this table or any code in this slice.

    The unique ``(workflow_run_id, sequence_number)`` index is the
    mechanism, not decoration: exactly one writer per run exists (a
    partial-unique active-run index plus one Celery task per
    ``workflow_run_id``), so a crash-replayed emit racing the same
    sequence number hits this constraint and becomes a no-op instead of a
    duplicate row.
    """

    __tablename__ = "workflow_run_events"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workflow_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workflow_runs.id"), nullable=False
    )
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    v: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    __table_args__ = (
        Index(
            "uq_workflow_run_events_run_sequence",
            "workflow_run_id",
            "sequence_number",
            unique=True,
        ),
        Index("ix_workflow_run_events_run_id", "workflow_run_id"),
    )


class RunConfirmation(Base):
    """Decision request presented at a CONFIRM pause -- one row per pause
    (ADR-075 decision 2, #1214 / AGT-W5A-DP).

    ``options`` is a list of ``{option_id, proposed_change, rationale,
    params_sha}``; ``proposed_change`` is stored VERBATIM -- the audit is
    what was shown to the seller, never a re-derivation from later run
    state. ``status`` mirrors the "string + CHECK, not a native DB enum"
    choice ``workflow_runs.status`` made in migration 034, so a later
    vocabulary addition stays additive.

    The partial unique index ``uq_run_confirmations_pending_run`` on
    ``workflow_run_id`` (filtered to ``status = 'pending'``) is the
    structural guard the confirmation-authorization ladder assumes: a run
    has at most one open decision request at a time, though any number of
    terminal (approved/declined/expired) rows may accumulate over its
    lifetime.

    This slice ships schema only -- the runner that writes these rows at a
    CONFIRM pause, and the route that resolves them, land in later W5-A
    slices (#1221-#1225).
    """

    __tablename__ = "run_confirmations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workflow_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workflow_runs.id"), nullable=False
    )
    tool_call_id: Mapped[str] = mapped_column(String(255), nullable=False)
    options: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    selected_option_id: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        Index("ix_run_confirmations_workflow_run", "workflow_run_id"),
        Index(
            "uq_run_confirmations_pending_run",
            "workflow_run_id",
            unique=True,
            postgresql_where="status = 'pending'",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'declined', 'expired')",
            name="ck_run_confirmations_status",
        ),
    )


class ToolExecution(Base):
    """Approved tool call dispatched to Celery — P2-B4 (#305).

    Promoted from an audit-only row to an idempotency ledger by ADR-073
    decision 3 (#1117 / AGT-W3A): ``workflow_run_id``/``tool_call_id``/
    ``operation`` plus the unique constraint over the three let
    ``WorkflowRunner`` (a later slice) SELECT-before-write on retry and
    replay a stored sanitized result byte-identically instead of re-calling
    TikTok. All three are nullable — pre-agent legacy rows (and the
    Celery-approval write path this class already served) have none of
    them, and that must keep inserting unchanged.
    """

    __tablename__ = "tool_executions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    approval_id: Mapped[str] = mapped_column(String(255), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(100), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    celery_task_id: Mapped[str | None] = mapped_column(String(255))
    outcome_json: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    error_category: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
    # --- Idempotency-ledger columns, ADR-073 decision 3 (#1117 / AGT-W3A) ---
    workflow_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_runs.id"))
    tool_call_id: Mapped[str | None] = mapped_column(String(255))
    operation: Mapped[str | None] = mapped_column(String(100))

    __table_args__ = (
        Index("ix_tool_executions_shop", "shop_id"),
        Index("ix_tool_executions_status", "shop_id", "status"),
        UniqueConstraint(
            "workflow_run_id",
            "tool_call_id",
            "operation",
            name="uq_tool_executions_run_call_operation",
        ),
    )


class WorkflowOutcomeRecord(Base):
    """Persisted workflow outcome metrics after tool execution — P2-B5 (#306)."""

    __tablename__ = "workflow_outcome_records"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    approval_id: Mapped[str] = mapped_column(String(255), nullable=False)
    execution_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tool_executions.id"), nullable=False
    )
    workflow_id: Mapped[str] = mapped_column(String(64), nullable=False)
    execution_status: Mapped[str] = mapped_column(String(20), nullable=False)
    metrics_json: Mapped[str] = mapped_column(Text, nullable=False)
    executed_at: Mapped[datetime] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_workflow_outcome_records_shop", "shop_id"),
        Index("ix_workflow_outcome_records_approval", "shop_id", "approval_id"),
        UniqueConstraint(
            "shop_id",
            "execution_id",
            name="uq_workflow_outcome_records_shop_execution",
        ),
    )
