"""Celery task shells for agent workflow execution (ADR-074 decision 4,
issue #1129 -- reconciled against the real `WorkflowRunner` by issue #1145).

Thin shells only (ADR-073 decision 1's rejected alternative is exactly "loop
inline in the Celery task"): **load context -> construct runner -> run**. No
loop or state-machine logic lives in this module -- that lives in
`WorkflowRunner` (`services/agent/runner/core.py`, #1119 / W3-A).

**What #1145 changed.** #1129 authored this module against `_RunnerProtocol`,
a placeholder shaped like `run(self)` / `resume(self, tool_call_id,
decision)`, because `WorkflowRunner` did not exist yet on the stack this
module was authored on. It has since landed (#1119, #1123) with a different,
real signature -- constructor-injected with keyword-only collaborators,
`run(workflow_run_id, *, product_ref)`, `resume(workflow_run_id, *, approved:
bool)`. `_construct_runner` below now builds the real thing and both task
bodies call the real methods; `_RunnerProtocol` is deleted (its own
docstring said it should be, once W3-A landed -- not graduated).

**`tool_call_id` threading + ledger/guard reachability (also #1145).**
`_construct_runner` is also where `ToolExecutionLedger` (`runner/ledger.py`,
#1121) and `ConcurrencyGuard` (`runner/concurrency.py`, #1122) get
constructed and handed to a `ProductToolExecutor` -- both were implemented,
reviewed and fully unit-tested, but structurally unreachable from any real
run before this, because nothing outside a test ever constructed a
`ProductToolExecutor` at all. `core.py`'s own #1145 change (threading
`block.call_id`/the pending call's `call_id` into
`execute(..., tool_call_id=...)`) is what makes the ledger's routing branch
reachable now that a caller here supplies `ledger`/`workflow_run_id` too.

**What this module can now build for real (issue #1173, closing the gap
#1145 flagged above as follow-up work).** `.importlinter.toml`'s
cross-package depth cap (`max_cross_package_depth = 2`) limits every import
this module makes into `services.agent` to that package's own public
depth-2 facade (`juli_backend.services.agent.<child>`) -- and `workers`'
`[allowed_edges]` row does not list `integrations` at all, so this module
can never import `juli_backend.integrations.tiktok` at any depth. That edge
is structural and permanent; it is also not actually needed here, since
`services` -> `integrations` (and `services` -> `core`) *are* allowed edges
-- `services/agent/composition.py` builds `read_resources`/`write_resources`
from inside `services/agent` for exactly this reason (below), the same way
it reaches the LLM adapter and tool registry.

The five named seams below are not blocked by a missing `integrations` edge
at all -- `workers` -> `services` is an allowed edge; only the depth-2 cap
on that edge stood in the way for two of them, and depth-2 caps apply only
*across* a top-level package boundary (`check_import_boundaries.py
::check_import`'s own `importer_package == target_package: return None`
short-circuit). `services/agent/composition.py` (new, #1173) is a
same-top-level-package (`services`) module that reaches every genuinely
deep collaborator directly, unrestricted, and exposes plain functions:

- `build_llm_service()` -- the real production LLM adapter
  (`services.agent.llm.openai_adapter.OpenAIResponsesAdapter`), still
  deliberately *not* re-exported at `services.agent.llm`'s own public facade
  (that package's `MODULE.md`: "so nothing depends on a concrete adapter by
  accident") -- `composition.py` is the one sanctioned place that concrete
  dependency is allowed to exist, reached the same depth-2-facade way
  `_playbook_for_run` below reaches `services.agent.playbooks`. Fails closed
  via `resolve_llm_config()`'s `require_env("OPENAI_API_KEY")` before the
  adapter is ever constructed.
- `build_product_tool_registry()` -- the real, populated Optimize Product
  `ToolRegistry` (`services.agent.tools.product.register_product_read_tools`
  / `...product_write.register_product_write_tools`), one level below
  `services.agent.tools`'s own public facade (which re-exports only the
  empty `ToolRegistry` class itself). No credentials needed to build this --
  it only registers `ToolSpec`s, never resolves marketplace access.
- `build_read_resources(session, shop_id)` / `build_write_resources(session)`
  (review round 1 rework) -- the real ADR-069 guarded `ProductionReadResources`
  / `SandboxWriteResources` bundles a run's tool calls actually need, built
  the same way `workers/services/polling/orchestrate.py` (production-read)
  and `services/execution/sandbox_guard.py` (sandbox-write, reused outright)
  already do -- see `composition.py`'s own "Marketplace resources" docstring
  section for the full rationale and the exact compliant import path used to
  reach `core.security`'s credential resolvers without adding a new
  deep-import baseline entry.

The third and fourth seams, `_playbook_for_run` and (implicitly, via
`composition.py`) nothing else, needed no new composition helper for the
playbook: the registry (`services.agent.playbooks::get_playbook`, issue
#1702) is *already* exposed at `services.agent.playbooks`'s
own depth-2 public facade (that package's own docstring) -- exactly the same
`from juli_backend.services.agent import <child> as <alias>` idiom
`api/routes/agent_runs.py::_resolve_optimize_product_prompt_pin` already
uses for the same package. `_default_llm_service`/`_default_tool_registry`/
`_default_read_resources`/`_default_write_resources` below all reach
`composition.py` the identical way.

**`_construct_runner` is now `async def` (review round 1 rework).**
Resolving real TikTok credentials is inherently a database read
(`resolve_read_credential_for_shop`/`resolve_sandbox_write_credential`,
both `async`) -- `_construct_runner` already receives the open `session`
(`AsyncSession`) `_run_agent_workflow_async`/`_resume_agent_workflow_async`
hold, so awaiting `_default_read_resources(session, shop_id)`/
`_default_write_resources(session)` inside it, and `await`-ing the call at
both call sites below, is the natural seam; no second session or sync
credential-resolution path was invented for this. This adds no branch/loop
logic to either task body (`test_agent_workflow_task_wiring.py`'s
`TestThinShellBodies` AST check is unaffected by an added `await`).

**Prompt-version/sha256 stamping (ADR-072).** Supplying the real playbook
here is also what makes stamping actually correct: `WorkflowRunner.run`
(`services/agent/runner/core.py`) already calls `compose(self._playbook
.workflow_key, self._playbook.version)` / `prompt_version(...)` /
`prompt_sha256(...)` itself and includes `prompt_version` on the
`WorkflowStartedEvent` payload it emits -- that seam already existed and
needed no change here, it was simply unreachable while `_default_playbook` (now `_playbook_for_run`)
raised. The separate `workflow_runs.prompt_version`/`.prompt_sha256`
*columns* are stamped at run-creation time by `api/routes/agent_runs.py`'s
`_resolve_optimize_product_prompt_pin` (issue #1145 territory, unchanged) --
`WorkflowRunner` itself never writes those columns back, by design (that
module's own docstring: "no direct database access here").

None of this changes what #1145 already proved: with the three seams
overridden for isolation (as `tests/unit/test_agent_workflow_task_wiring.py`
still does for its non-composition-focused tests), this module constructs a
real `WorkflowRunner` with its real keyword-only signature; separately
(`tests/unit/test_agent_workflow_ledger_guard_reachability.py`), a WRITE
call dispatched through a real `WorkflowRunner` genuinely reaches both
`ToolExecutionLedger` and `ConcurrencyGuard`. What #1173 adds is that the
*default*, non-overridden path -- a real enqueued run -- now constructs a
real `LLMService`, `ToolRegistry`, `Playbook`, and (review round 1 rework)
real guarded `ProductionReadResources`/`SandboxWriteResources` too, not just
a real `WorkflowRunner` shell around seams that always raised or left the
tool executor's marketplace access unset.

Both tasks stay `acks_late=True, max_retries=1` (ADR-074 decision 4): a
worker crash redelivers the task once, and the retried worker reconstructs
entirely from `workflow_runs.state` -- `_load_context` always re-reads the
row fresh, so a redelivered task naturally resumes from wherever the row
currently is rather than restarting.

**Enqueue + cancel signal (issue #1145's remaining scope, closed in the same
change as the docstring above).** `POST /v1/demo/runs` (`api/routes/
agent_runs.py`) now creates the `workflow_runs` row and calls
`run_agent_workflow.delay(str(run_id))` -- Gap 2 of #1145, previously
nothing in production code ever enqueued either task. `_construct_runner`
also now wires a `cancel_check` (`_make_cancel_check` below) that reads
`workflow_runs.cancel_requested` fresh from the database on every
`WorkflowRunner` checkpoint poll -- Gap 3, fed by `POST /v1/demo/runs/{id}/
cancel` writing that column from a different process. As of #1173 (plus its
review-round-1 rework above), the enqueue path and the five composition
seams together mean a real enqueued run genuinely constructs every
collaborator `WorkflowRunner`/`ProductToolExecutor` need -- the one thing
still not exercised anywhere in this repo's test suite is an actual live
OpenAI completion and a live TikTok API round trip, which stay #1124's HITL
live smokes by design (no live call is ever made from a unit or integration
test in this module's own suite).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
import uuid
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import create_engine as create_sync_engine
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, sessionmaker

from juli_backend.database.tenant_context import (
    with_sticky_shop_scope,
    with_sticky_shop_scope_sync,
)
from juli_backend.models.models import Product, WorkflowRun
from juli_backend.models.models import WorkflowRunEvent as WorkflowRunEventRow
from juli_backend.services.agent import card_reactivation as card_reactivation_module
from juli_backend.services.agent import crash_classification as crash_module
from juli_backend.services.agent import events as events_module
from juli_backend.services.agent import runner as runner_module
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

if TYPE_CHECKING:
    # Annotation-only, and via the depth-2 services facade: `workers` has no
    # allowed edge to `integrations` at any depth (module docstring above),
    # so the read-resources union is referenced through `composition`'s
    # public `AgentReadResources` alias instead.
    from juli_backend.services.agent import composition as composition_module

logger = logging.getLogger(__name__)

# Re-bound from depth-2 facade imports for crash handling
StopReason = runner_module.StopReason
classify_crash_stop_reason = crash_module.classify_crash_stop_reason
publish_event_best_effort = events_module.publish_event_best_effort
WorkflowRunStatus = runner_module.WorkflowRunStatus
WorkflowFailedEvent = events_module.WorkflowFailedEvent
WorkflowFailedPayload = events_module.WorkflowFailedPayload


class RunnerCompositionUnavailableError(RuntimeError):
    """Retired as of issue #1173 -- previously raised by one of the
    `_default_*` seams below when the real collaborator it stood in for was
    not reachable from `workers/` under the import boundary (see git history
    on this module for the pre-#1173 docstring). That failure mode no longer
    occurs: `services/agent/composition.py` (new, #1173) closes the actual
    reachability gap, so none of the seams below can fail for "unreachable"
    reasons anymore. The class is kept, unused, rather than deleted, only
    because deleting a public exception type is itself a breaking change
    worth its own deliberate commit -- nothing in this module raises it.
    The seams that can still fail closed (`_default_llm_service` on a
    missing `OPENAI_API_KEY`; `_default_read_resources`/
    `_default_write_resources`, added in review-round-1 rework, on a
    missing `TIKTOK_APP_KEY`/`TIKTOK_APP_SECRET` or an unprovisioned
    credential row) now raise the plain `RuntimeError`/`NotFound` the
    underlying `require_env`/repository call itself produces, naming the
    missing prerequisite precisely -- wrapping that in this class would
    misrepresent a present, working collaborator with an absent credential
    as a structural reachability problem, which it is not."""


def _database_url() -> str:
    return get_async_database_url()


def _ensure_session_factory() -> async_sessionmaker:
    from juli_backend.database.database import ensure_worker_session_factory

    return ensure_worker_session_factory(_database_url())


async def _resolve_run_shop_id(session: AsyncSession, run_id: uuid.UUID) -> uuid.UUID | None:
    """Learn which shop owns this run, before any tenant scope exists (#1883).

    THE BOOTSTRAP PROBLEM. `_load_context` reads `workflow_runs`, which is
    RLS-gated, so it cannot run until a scope is open — and the scope needs the
    `shop_id` that only that row carries. Something has to break the circle.

    ADR-089 decision 3 already answers this class of question, once: the only
    sanctioned cross-tenant read is an enumeration that returns identifiers and
    scheduling metadata, never tenant data.
    `enumerate_active_workflow_runs()` (SECURITY DEFINER, `search_path` pinned,
    EXECUTE granted only to `juli_app` — migration 051, widened to
    `waiting_approval` by 052) is exactly that enumeration, and `reaper.py`
    already learns `(run_id, shop_id)` from it before it scopes. This filters
    the same function to one run rather than inventing a second exemption; the
    filter is pushed into SQL so nothing but the one shop id crosses back.

    RETURNS `None` when the run is not in an active status — `queued`,
    `running` or `waiting_approval`. Both task bodies are entered against one
    of those three, so a `None` means the run is already terminal or gone. The
    caller's scope entry then refuses rather than proceeding with no tenant,
    which is the fail-closed answer: there is no shop to act on behalf of.

    WHEN THE FUNCTION IS NOT THERE. A Postgres database is not automatically a
    MIGRATED Postgres database. Two test modules build their schema straight
    from `Base.metadata.create_all`, which knows about tables and nothing about
    migration 051 — so the enumeration simply does not exist there, and
    assuming it does turned every run on such a database into an
    `UndefinedFunctionError`. The fallback below is for that, and only that:
    SQLSTATE 42883 and nothing else. An RLS refusal is 42501 and must keep
    propagating, because "the policy said no" and "the function is missing" are
    opposite diagnoses and a broad `except` would report the first as the
    second.
    """
    if session.get_bind().dialect.name != "postgresql":
        # SQLite (unit tests) has neither the function nor RLS. The same
        # dialect branch, and the same reasoning, as
        # `reaper._enumerate_active_runs`: an ordinary query stands in. It is
        # deliberately not status-filtered — there is no policy here for a
        # status filter to protect, and a redelivered task must still resolve.
        return await _resolve_run_shop_id_by_row(session, run_id)

    try:
        result = await session.execute(
            text(
                "SELECT out_shop_id FROM public.enumerate_active_workflow_runs() "
                "WHERE out_run_id = CAST(:run_id AS uuid)"
            ).bindparams(run_id=str(run_id))
        )
        return result.scalars().first()
    except ProgrammingError as exc:
        if not _is_undefined_function(exc):
            raise
        logger.info(
            "agent_run_shop_id_enumeration_absent",
            extra={
                "run_id": str(run_id),
                "reason": (
                    "public.enumerate_active_workflow_runs() is not defined on this "
                    "database (migration 051 has not run); falling back to a direct "
                    "workflow_runs read for the bootstrap"
                ),
            },
        )

    # Postgres aborts the whole transaction on a failed statement, so every
    # statement after one raises `InFailedSqlTransaction` until it is rolled
    # back. Nothing has been written at this point — this is the first read of
    # the unit of work — so the rollback discards nothing.
    await session.rollback()
    return await _resolve_run_shop_id_by_row(session, run_id)


async def _resolve_run_shop_id_by_row(session: AsyncSession, run_id: uuid.UUID) -> uuid.UUID | None:
    """Read the shop id straight off the row, for databases with no enumeration.

    NOT status-filtered, unlike the enumeration it stands in for. There is no
    policy here for a status filter to protect: this path is only ever taken on
    a database that has no RLS in force over `workflow_runs` — SQLite, which
    has none at all, or a `create_all` schema, which has neither the policies
    nor the SECURITY DEFINER function migration 051 installs together. On the
    deployed database the enumeration answers and this is never reached.
    """
    result = await session.execute(select(WorkflowRun.shop_id).where(WorkflowRun.id == run_id))
    return result.scalars().first()


# `undefined_function`. Named rather than inlined so the contrast with 42501
# (`insufficient_privilege`, an RLS refusal) is legible at the catch site.
_UNDEFINED_FUNCTION_SQLSTATE = "42883"


def _is_undefined_function(exc: DBAPIError) -> bool:
    """Is this the driver saying the function does not exist, and nothing else?

    Both drivers this repo uses surface the SQLSTATE on the wrapped DBAPI
    exception: asyncpg as `sqlstate`, psycopg2 as `pgcode` (asyncpg carries
    both). Matching on the code rather than on the exception class keeps the
    check driver-agnostic and, more importantly, keeps it narrow — the class
    `sqlalchemy.exc.ProgrammingError` alone covers a large family of errors
    that must not silently downgrade to a fallback query.
    """
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return code == _UNDEFINED_FUNCTION_SQLSTATE


def _shop_scoped_session_factory(shop_id: uuid.UUID | None):
    """`_ensure_session_factory`, wrapped so every session it hands out already
    holds a sticky shop scope (#1883).

    `PersistingEventSink` opens a FRESH session per `emit` and commits it —
    that is its contract (ADR-074 decision 3), and it is why the sink cannot
    inherit the task's own scope. Under RLS as `juli_app` that session sees no
    tenant, and `workflow_run_events`'s INSERT policy
    (`EXISTS (... workflow_runs.shop_id = app_current_shop_id())`) refuses
    every row — so the run dies on its first emitted event.

    Scoping the FACTORY rather than the sink keeps the fix where the shop id is
    known. The sink is constructed per run and never outlives it, so a factory
    bound to one shop is exactly as narrow as the sink itself.
    """
    factory = _ensure_session_factory()

    @contextlib.asynccontextmanager
    async def _scoped_session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            async with with_sticky_shop_scope(session, shop_id):
                yield session

    return _scoped_session


@contextlib.asynccontextmanager
async def _scoped_ledger_session(shop_id: uuid.UUID | None) -> AsyncIterator[Session]:
    """`_sync_ledger_session` under a sticky shop scope (#1883).

    `ToolExecutionLedger` writes the RLS-gated `tool_executions` and commits
    four times per write (`ledger.py:368/378/389/396`), so a scope applied once
    would be gone by the second statement. `_make_cancel_check` reads
    `workflow_runs.cancel_requested` on this same session at every runner
    checkpoint, and that read is gated too.

    An async context manager wrapping a sync one, so both scopes can be entered
    in a single `async with` header in the task body — the thin-shell contract
    (`test_agent_workflow_celery_tasks.py`) forbids branch logic there, and a
    second nesting level would only obscure the shape.
    """
    with _sync_ledger_session() as sync_session:
        with with_sticky_shop_scope_sync(sync_session, shop_id):
            yield sync_session


@contextlib.contextmanager
def _sync_ledger_session() -> Iterator[Session]:
    """A throwaway sync `Session` for `ToolExecutionLedger`
    (`ledger.py`'s own docstring: "cheap and stateless beyond the injected
    Session" -- a fresh engine per task invocation is deliberate, matching
    that module's own scoping, not an oversight).

    Routes through `workers.tasks.database.get_sync_database_url` rather
    than reading `DATABASE_URL` here directly -- `test_worker_database_url
    .py`'s AC5 keeps `os.getenv("DATABASE_URL", ...)` to that one file as
    the sole choke point across `workers/tasks/`.

    A context manager (#1145 reconciliation) so the task shells can bind it
    in their `async with` header instead of a `try/finally` body: #1129's
    `test_task_body_has_no_loop_or_branch_logic` forbids `ast.Try` in a task
    body, and that guard is worth keeping intact. Disposing the engine on
    exit also closes the per-invocation connection pool, which the previous
    bare-`Session` form leaked once per task run.
    """
    from juli_backend.workers.tasks.database import get_sync_database_url

    engine = create_sync_engine(get_sync_database_url())
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


async def _load_context(session: AsyncSession, run_id: uuid.UUID) -> tuple[WorkflowRun, Product]:
    """Load the current `workflow_runs` row plus its bound `products` row --
    the run-state blob (I6) and the product identity `ProductToolExecutor`
    binds at construction. Reads fresh on every call, including a
    redelivered retry: no task-local cache anywhere in this module."""
    run = await session.get(WorkflowRun, run_id)
    if run is None:
        raise LookupError(f"workflow_runs row not found for run_id={run_id}")
    product = await session.get(Product, run.product_id)
    if product is None:
        raise LookupError(f"products row not found for product_id={run.product_id}")
    # Fast track P23 (D30.1c): the run's execution baseline, before the runner
    # starts (a resume finds it already stored: one cheap read, no new row).
    await _capture_execution_baseline(run)
    return run, product


def _default_llm_service():
    """The real ADR-071 `LLMService` (issue #1173) -- `composition.py`'s
    `build_llm_service()`, reached via the depth-2 facade
    `juli_backend.services.agent` (see module docstring). Fails closed with
    a precise `RuntimeError` naming `OPENAI_API_KEY` when that variable is
    absent or blank, before any adapter is constructed -- never a silent
    fake."""
    from juli_backend.services.agent import composition as composition_module

    return composition_module.build_llm_service()


def _default_tool_registry():
    """The real, populated ADR-069 `ToolRegistry` (issue #1173) --
    `composition.py`'s `build_product_tool_registry()`, reached the same
    depth-2-facade way as `_default_llm_service` above."""
    from juli_backend.services.agent import composition as composition_module

    return composition_module.build_product_tool_registry()


def _playbook_for_run(run: WorkflowRun):
    """The real, concrete `Playbook` THIS run executes (issue #1702) --
    resolved from the run's own `workflow_key` (#1701's column) through
    `services.agent.playbooks`'s registry, reached at that package's own
    depth-2 public facade, so no `composition.py` helper is needed for this
    one (see module docstring).

    Replaces `_default_playbook`, which returned `OPTIMIZE_PRODUCT_PLAYBOOK`
    for every run no matter which card started it -- finding F3 of #1365's
    audit. `approve_action_card` stamps the key from the same registry this
    reads, so the playbook the worker executes is the one the seller's card
    named. `UnregisteredWorkflowError` propagates: a run whose workflow
    cannot be resolved must fail loudly, never execute a substitute.
    """
    from juli_backend.services.agent import playbooks as playbooks_module

    return playbooks_module.get_playbook(run.workflow_key)


async def _default_read_resources(
    session: AsyncSession, shop_id: uuid.UUID
) -> composition_module.AgentReadResources:
    """The real ADR-069 guarded read resources (issue #1173 review-round-1
    rework, amended by issue #1302) -- `composition.py`'s `build_read_resources`,
    reached the same depth-2-facade way as `_default_llm_service` above.
    `async` because credential resolution is a database read; awaited by
    `_construct_runner` below. Fails closed with a precise `RuntimeError`
    naming `TIKTOK_APP_KEY`/`TIKTOK_APP_SECRET` when either is absent, or
    `NotFound` when no credential row is provisioned -- never a silent fake,
    and never `None` (unlike the pre-rework `ProductToolExecutor` this
    replaced, which left `read_resources` unset and crashed uncaught on the
    first tool call instead).

    Issue #1302 amendment: the sandbox shop reads through
    SandboxWriteResources. P61-A (D71.1): every other shop reads through
    its OWN read credential and merchant id; `shop_id` is required (no
    fallback to the configured production merchant) and a shop with no
    read credential fails closed with `NoReadCredentialForShop`."""
    from juli_backend.services.agent import composition as composition_module

    return await composition_module.build_read_resources(session, shop_id=shop_id)


async def _default_write_resources(session: AsyncSession):
    """The real ADR-069 guarded `SandboxWriteResources` (issue #1173
    review-round-1 rework) -- `composition.py`'s `build_write_resources`
    with no capability: every leg's default. Only the confirmed resume leg
    can replace it with the shop's own production resources
    (`_write_resources_for_leg`, fast track P61-F),
    reached the same depth-2-facade way as `_default_read_resources` above.
    Fails closed the same two ways."""
    from juli_backend.services.agent import composition as composition_module

    return await composition_module.build_write_resources(session)


def _make_cancel_check(sync_session: Session, run_id: uuid.UUID) -> Callable[[], bool]:
    """Build the `cancel_check` `WorkflowRunner` polls at every checkpoint
    (issue #1145 Gap 3) -- reads `workflow_runs.cancel_requested` fresh from
    the database on every call, never a cached snapshot.

    `POST /v1/demo/runs/{id}/cancel` (`api/routes/agent_runs.py`) writes
    this column from the API process; this callable is read from a worker
    process, on the same `sync_session` this task shell binds for the
    ledger, across however many checkpoint polls one `run()`/`resume()`
    call makes. A `Session.get(WorkflowRun, run_id)`-backed check would
    return the identity-map-cached row after its first load and never see
    the API's write again for the rest of this session's lifetime --
    exactly the trap this avoids. Selecting a single column (never the full
    mapped entity) is what keeps this a real query on every call instead of
    an identity-map hit: SQLAlchemy's identity map only caches whole-entity
    loads by primary key, not column-only `select()`s.
    """

    def _cancel_check() -> bool:
        value = sync_session.execute(
            select(WorkflowRun.cancel_requested).where(WorkflowRun.id == run_id)
        ).scalar_one()
        return bool(value)

    return _cancel_check


class _NullEventPublisher:
    """A structural `EventPublisher` (`services.agent.events.EventPublisher`
    -- `async def publish(self, channel, message)`) that no-ops. Bound to
    `PersistingEventSink` when `REDIS_URL` is unset (`_resolve_event_
    publisher` below).

    `PersistingEventSink`'s constructor requires a non-`None` `publisher` --
    unlike `api/routes/agent_runs.py`'s subscriber side, where `None` is
    itself a valid "no live tier configured" answer the route branches on,
    there is no such branch inside the sink: it always calls `self.
    _publisher.publish(...)` after its INSERT commits. `PersistingEventSink
    .emit`'s own contract already treats a publish failure as logged and
    swallowed -- correctness never depends on it (ADR-074 decision 3) -- so
    a real `redis.asyncio.Redis` pointed at an unreachable URL would degrade
    exactly the same way this does. This class only avoids deliberately
    dialling out to nothing when no `REDIS_URL` was ever configured at all.
    """

    async def publish(self, channel: str, message: str) -> None:
        return None


def _resolve_event_publisher():
    """The `EventPublisher` `_construct_runner` hands to `PersistingEventSink`
    (ADR-074 decision 3). Mirrors `api/routes/agent_runs.py::
    _resolve_redis_event_subscriber`'s `REDIS_URL` resolution and `redis
    .from_url(url, decode_responses=True)` construction -- the codebase's
    one existing Redis pub/sub wiring idiom for this event-streaming
    feature, reused here rather than invented fresh. Diverges from that
    sibling only where the two protocols diverge: the subscriber side
    returns `None` for "no live tier" and the caller (the SSE route)
    branches on that explicitly; `PersistingEventSink` has no such branch,
    so an unset `REDIS_URL` here returns `_NullEventPublisher` instead --
    Redis absence must not threaten correctness (ADR-074 decision 3), and
    the `agent_broker_guard` fail-closed check that gates the Celery broker
    itself is a separate, orthogonal concern (`AGENT_WORKFLOWS_ENABLED`
    governs the *queue*, never whether the event-relay tier exists).
    """
    url = (os.getenv("REDIS_URL", "") or "").strip()
    if not url:
        return _NullEventPublisher()

    import redis.asyncio as redis

    return redis.from_url(url, decode_responses=True)


async def _write_resources_for_leg(
    session: AsyncSession,
    run: WorkflowRun,
    product: Product,
    *,
    resume_approved: bool,
    staged_image: bool,
    is_revert: bool,
) -> tuple[Any, str | None, Any]:
    """The write resources for this leg, the pending call id when they are the shop's own,
    and the live leg itself (``composition.AgentWriteLeg``, else ``None``) -- it carries the
    "before" the shop member approved, which the executor's read-back must still see
    (ADR-116 §6). A D7 refusal raises ``write_approval.WriteApprovalRefused``: no write.

    Fast track P61-F (D71.2). Every leg is on the sandbox merchant (today's
    behaviour) EXCEPT the resume leg of a run whose seller just approved the
    pending confirmation: that one write is resolved on its own through the
    ADR-085 gates (``composition.resolve_agent_write_leg``), keyed by the run's
    shop and product and the pending tool's name -- never the model's payload.
    The pending confirmation is read from the run's persisted state, so a leg
    that is not a confirmed resume (a first leg, a decline, a lever-flow
    re-check) never reaches the resolver and never spends an authorization.
    """
    from juli_backend.services.agent import composition as composition_module

    pending = run.state.get("pending_confirmation") if isinstance(run.state, dict) else None
    if resume_approved and isinstance(pending, dict) and pending.get("tool_name"):
        arguments = pending.get("arguments")
        source_mode = None
        if is_revert and run.reverts_run_id is not None:
            source = await session.get(WorkflowRun, run.reverts_run_id)
            source_mode = source.write_mode if source is not None else None
        leg = await composition_module.resolve_agent_write_leg(
            session,
            shop_id=run.shop_id,
            run_id=run.id,
            tiktok_product_id=product.tiktok_product_id,
            tool_name=str(pending["tool_name"]),
            # The model's argument can only ever REFUSE a live write.
            staged_image=staged_image
            or bool(isinstance(arguments, dict) and arguments.get("attach_staged_image")),
            is_revert=is_revert,
            source_write_mode=source_mode,
            pending=pending,
        )
        if leg.live:
            run.write_mode = composition_module.WRITE_MODE_LIVE
            await session.commit()
            return leg.resources, str(pending["call_id"]), leg
        run.write_mode = composition_module.WRITE_MODE_SIMULATED
    return await _default_write_resources(session), None, None


#: P76-6: how many of the shop's best sellers have their description read (TikTok
#: GetProduct, one call each) for the voice profile; the first ones become its examples.
VOICE_PROFILE_DETAIL_READS = 5


@functools.cache
def _voice_profile_cache() -> Any:
    """The process-wide voice-profile cache (P76-6), built on first use."""
    from juli_backend.services.optimize_product import voice_profile as voice_module

    return voice_module.VoiceProfileCache(clock=lambda: datetime.now(UTC))


async def _voice_profile_block(
    session: AsyncSession, run: WorkflowRun, product: Product, read_resources: Any
) -> Any:
    """The shop's ``voice_profile`` opening-context block (P76-6, D78), cached per shop.

    The shop's listings come from ``products`` -- best sellers first (``revenue``,
    then ``units_sold``, then catalog order) -- one query; the descriptions of the
    :data:`VOICE_PROFILE_DETAIL_READS` best sellers other than the bound product come
    from TikTok, one read each (a failed read only drops that description). A worker
    leg only: no reviewer route reaches this.
    """
    from juli_backend.services.agent import composition as composition_module
    from juli_backend.services.optimize_product import voice_profile as voice_module

    cache = _voice_profile_cache()
    hit, block = cache.get(run.shop_id)
    if hit:
        return block
    rows = (
        await session.execute(
            select(Product.tiktok_product_id, Product.title)
            .where(Product.shop_id == run.shop_id, Product.title.is_not(None))
            .order_by(
                Product.revenue.desc(), Product.units_sold.desc(), Product.created_at, Product.id
            )
            .limit(voice_module.MAX_LISTINGS)
        )
    ).all()
    listings: list[Any] = []
    examples: list[Any] = []
    reads = 0
    for tiktok_product_id, title in rows:
        listing = voice_module.ShopListing(title=str(title))
        if (
            tiktok_product_id != product.tiktok_product_id
            and read_resources is not None
            and reads < VOICE_PROFILE_DETAIL_READS
        ):
            reads += 1
            detail = composition_module.read_listing_detail(read_resources, tiktok_product_id)
            if detail is not None:
                brand = detail.get("brand")
                listing = voice_module.ShopListing(
                    title=str(detail.get("title") or title),
                    description_html=detail.get("description") or None,
                    brand=(brand.get("name") or None) if isinstance(brand, Mapping) else None,
                )
                examples.append(listing)
        listings.append(listing)
    profile = voice_module.build_voice_profile(listings, example_listings=examples)
    block = voice_module.voice_profile_context(profile)
    cache.put(run.shop_id, block)
    return block


async def _attach_voice_profile(
    session: AsyncSession, run: WorkflowRun, product: Product, read_resources: Any
) -> None:
    """Put the shop's voice profile into a fresh run's opening context (P76-6).

    Only before the model's first turn (one opening message, no iteration yet) and only
    once; a later leg, or a run whose opening context already carries one, is left
    alone. Never fails the run: a profile that cannot be built is logged and skipped.
    """
    import json

    state = run.state if isinstance(run.state, dict) else {}
    window = state.get("conversation_window")
    if state.get("iteration_count") or not isinstance(window, list) or len(window) != 1:
        return
    try:
        opening = json.loads(str(window[0].get("content") or ""))
    except (ValueError, AttributeError):
        return
    if not isinstance(opening, dict) or "voice_profile" in opening:
        return
    try:
        block = await _voice_profile_block(session, run, product, read_resources)
    except Exception:  # advisory context: the run proceeds without it
        logger.exception("voice_profile_unavailable", extra={"run_id": str(run.id)})
        return
    if not block:
        return
    opening["voice_profile"] = block
    new_window = [{**window[0], "content": json.dumps(opening)}]
    run.state = {**state, "conversation_window": new_window}
    # Written now, under the run's own shop scope: a later autoflush could land inside
    # another scope (the sandbox credential read) where the row is not visible.
    await session.flush()


async def _card_evidence(session: AsyncSession, run: WorkflowRun) -> tuple[tuple[str, str], ...]:
    """P79: the evidence codes of the action card this run was approved from, as
    ``(code, source tag)``; ``()`` for a run with no card or a card without evidence.
    Advisory: a read that fails leaves the run with TikTok's and Juli's own codes."""
    if run.action_card_id is None:
        return ()
    from juli_backend.models.models import ActionCard
    from juli_backend.services.agent import run_context as run_context_module

    try:
        payload = await session.scalar(
            select(ActionCard.recommendation_payload).where(ActionCard.id == run.action_card_id)
        )
    except DBAPIError:
        logger.warning("card_evidence_unread", extra={"run_id": str(run.id)})
        return ()
    return run_context_module.card_evidence(payload)


async def _construct_runner(
    session: AsyncSession,
    sync_session: Session,
    run: WorkflowRun,
    product: Product,
    *,
    resume_approved: bool = False,
):
    """Construct the real `WorkflowRunner` for `run` -- the one-line wiring
    point issue #1145 restores (ADR-073 decision 1). Builds a
    `ToolExecutionLedger` and a `ConcurrencyGuard` and hands both to a
    `ProductToolExecutor`, so a WRITE this run dispatches genuinely reaches
    both (see module docstring). `read_resources`/`write_resources` are now
    the real guarded `ProductionReadResources`/`SandboxWriteResources`
    (issue #1173 review-round-1 rework) -- `_default_read_resources`/
    `_default_write_resources` above, `await`-ed here because credential
    resolution is a database read against the same `session` this function
    already receives. This function is `async def` for exactly that reason
    (it was plain `def` before this rework); both call sites below now
    `await` it.

    `event_sink` is the real `PersistingEventSink` (ADR-074 decision 3,
    issue #1171) -- INSERT + commit to `workflow_run_events` first, then
    best-effort Redis publish (`_resolve_event_publisher` above). Built from
    `_ensure_session_factory()`, the same memoized-per-URL session factory
    `_run_agent_workflow_async`/`_resume_agent_workflow_async` already call
    for their own `session` (`database/database.py::
    ensure_worker_session_factory` caches by URL, so this is not a second
    engine/connection pool) -- `PersistingEventSink` opens its own fresh
    session per `emit` regardless of the caller's own transaction, matching
    its own module docstring's "a fresh session per emit" contract, never
    the `session` this function also threads into `JsonbConversationStore`.
    Unit/test paths keep injecting fakes the same way they always have: by
    monkeypatching `services.agent.runner.WorkflowRunner` itself (this
    module's own `test_agent_workflow_task_wiring.py`), and now also the
    two new `_default_read_resources`/`_default_write_resources` seams the
    same way the other three are already monkeypatched, not by adding
    parameters here -- `_construct_runner`'s signature is unchanged, only
    what it builds by default (and its `async`-ness) is.
    """
    from juli_backend.services import lever_flows as lever_flows_module
    from juli_backend.services import run_changes as run_changes_module
    from juli_backend.services.agent import composition as composition_module
    from juli_backend.services.agent import events as events_module
    from juli_backend.services.agent import run_context as run_context_module
    from juli_backend.services.agent import runner as runner_module
    from juli_backend.services.content_cards import driver as content_driver_module
    from juli_backend.services.execution import refuse_reviewer_off_sandbox

    # batch-1201 (#174): a partner reviewer's queued leg (Duyệt, confirmation, "Đã áp dụng",
    # content resume) is built only for Juli's sandbox shop -- before any client or model.
    await refuse_reviewer_off_sandbox(session, run.shop_id)
    registry = _default_tool_registry()
    concurrency_guard = runner_module.ConcurrencyGuard(
        basis_snapshot=run.state.get("basis_snapshots", {})
    )

    def _product_detail():
        return concurrency_guard.get_product_detail() or run.state.get("product_detail")

    # Fast track P8-C (ADR-109 d.9): a "Hoàn tác" run carries its plan in its
    # state. It is the same executor in a narrower mode -- the revert playbook
    # and a deterministic planner in place of the LLM; every event, the
    # CONFIRM pause and the ledger are unchanged.
    revert_plan = run_changes_module.revert_plan_from_state(run.state)
    # Fast track P10-B: a cover-image or Seller Center promotion run (a "lever
    # flow") is the same executor with its own playbook and deterministic
    # planner, plus the seller's photo for the cover image.
    flow = (
        None
        if revert_plan
        else await lever_flows_module.wiring_for_run(
            session, sync_session, run, product, product_detail=_product_detail
        )
    )
    # ADR-116 §5 (D76): the shop's OpenAI gate for this leg -- its consent per input
    # kind, read once here -- shared by the model, the image inspector and the
    # content drafter. Revert and lever-flow legs make no model call.
    llm_gate = (
        None if revert_plan or flow else await _open_llm_gate(session, sync_session, run.shop_id)
    )
    # Fast track P14-E: a content run ("Juli soạn · bạn làm") is the same
    # executor with a deterministic planner that makes the one drafting call.
    content = (
        None
        if revert_plan or flow
        else await content_driver_module.wiring_for_run(session, run, product, llm_gate=llm_gate)
    )
    playbook = (
        run_changes_module.REVERT_LISTING_PLAYBOOK
        if revert_plan
        else flow.playbook
        if flow
        else _playbook_for_run(run)
    )
    # #1939: the ledger stamps this run's workflow key into every fresh
    # dispatch's `payload_json`, which is where `record_workflow_outcome` reads
    # it back from (`extract_workflow_id`). Referenced off the playbook, never
    # retyped: the value is the registry key `approve_action_card` stamped on
    # this run (#1702), in the same namespace as `VALIDATED_WORKFLOW_IDS` --
    # not the prompt-directory name, and not parsed out of
    # `workflow_runs.prompt_version`.
    ledger = runner_module.ToolExecutionLedger(
        sync_session, shop_id=run.shop_id, workflow_id=playbook.workflow_key
    )
    read_resources = await _default_read_resources(session, shop_id=run.shop_id)
    if not (revert_plan or flow or content) and any(
        "update_product_listing" in step.tools for step in playbook.steps
    ):
        # P76-6 (D78): prompt v4 edits in the shop's own voice.
        await _attach_voice_profile(session, run, product, read_resources)
    write_resources, live_call, live_leg = await _write_resources_for_leg(
        session,
        run,
        product,
        resume_approved=resume_approved,
        staged_image=bool(flow and flow.staged_image_uri),
        is_revert=bool(revert_plan),
    )
    # Fast track P61-B/F (D71.2): record where this run's writes land. A leg on
    # the sandbox merchant is `simulated` (the run surface never says the seller's
    # shop changed, and measurement skips it); only a leg built from the shop's own
    # production resources is `live`, and a run that already wrote live stays live.
    # A shop the owner turned production writes on for is left undecided (NULL)
    # until the seller approves: the write is resolved at the resume leg, and a
    # "chay thu" label on a card still waiting for approval would be a guess.
    if run.write_mode != composition_module.WRITE_MODE_LIVE and (
        resume_approved
        or not await composition_module.shop_production_write_possible(session, run.shop_id)
    ):
        run.write_mode = composition_module.write_mode_of(write_resources)
    tool_executor = runner_module.ProductToolExecutor(
        registry=registry,
        product_id=product.tiktok_product_id,
        read_resources=read_resources,
        write_resources=write_resources,
        ledger=ledger,
        workflow_run_id=run.id,
        concurrency_guard=concurrency_guard,
        # #1208: without this the inspect step reports inspected=False and the
        # run still completes -- degraded, never broken.
        image_inspector=composition_module.build_image_inspector(llm_gate),
        # #1389: raw product detail from get_product_information, persisted
        # across CONFIRM pause in run.state so update_product_listing can
        # access it on resume without a second vendor call. Retrieved from
        # run.state (the persisted RunState.product_detail).
        product_detail=run.state.get("product_detail"),
        # B9: no `sku_refs=` here on purpose -- the executor builds the closed
        # `sku_ref` map from the run's product read (this leg's
        # get_product_information, else the product_detail above), for every
        # leg this function builds (LLM, lever flow, content, revert, resume).
        # P8-C: every recorded WRITE persists its fields' before/after values
        # on this run (`run_write_values`), through the ledger's own session.
        write_value_recorder=run_changes_module.SqlWriteValueRecorder(
            sync_session, shop_id=run.shop_id, workflow_run_id=run.id
        ),
        restore_main_image_uris=revert_plan.restore_main_image_uris if revert_plan else None,
        revert_expected=revert_plan.expected if revert_plan else None,
        revert_expected_hashes=revert_plan.expected_hashes if revert_plan else None,
        # P10-B: the seller's checked photo, the TikTok URI already staged from
        # it (the consent's resume leg), and where a new staging is kept.
        pending_image_bytes=flow.pending_image_bytes if flow else None,
        staged_image_uri=flow.staged_image_uri if flow else None,
        on_image_staged=flow.on_image_staged if flow else None,
        # P64 (D73.5): the shop's "Từ không được dùng" the run's opening context
        # carries (approval) gate every drafted listing before the seller is asked.
        banned_terms=[
            str(term)
            for term in run_context_module.opening_shop_rules(run.state).get("banned_terms", [])
        ],
        # P65 (D74): a create_promotion run's discount range, from the same opening context.
        discount_rules=run_context_module.opening_shop_rules(run.state).get("discount"),
        # ADR-116 §6 (D76): a live leg's write must find the approved "before" on the
        # shop when it reads immediately before writing; a refusal is audited by name.
        approved_before=live_leg.approved_before if live_leg is not None else None,
        approved_before_hashes=(live_leg.approved_before_hashes if live_leg is not None else None),
        approved_tool_name=(
            str(run.state["pending_confirmation"]["tool_name"]) if live_leg is not None else None
        ),
        # P79: the card's own evidence codes join TikTok's and Juli's check of the
        # listing as the codes a listing edit may cite.
        card_evidence=await _card_evidence(session, run),
        on_read_back_refused=(
            run_changes_module.SqlReadBackRefusalAudit(
                sync_session, shop_id=run.shop_id, workflow_run_id=run.id
            )
            if live_leg is not None
            else None
        ),
    )
    conversation_store = runner_module.JsonbConversationStore(session)
    # #1890: PersistingEventSink now scopes its own per-emit session from a
    # `shop_id` given at construction (`with_shop_scope` -- the sink commits
    # once per emit, so the non-sticky scope is enough), retiring #1883's
    # `_shop_scoped_session_factory` wrapping for this call site. The bare
    # `_ensure_session_factory()` is safe here precisely because the sink
    # itself, not this caller, now owns keeping `workflow_run_events`'s
    # INSERT policy satisfied.
    event_sink = events_module.PersistingEventSink(
        _ensure_session_factory(), _resolve_event_publisher(), shop_id=run.shop_id
    )
    # #1939: the async seam where a terminal WRITE records its outcome. Built
    # on the same shop-scoped factory as the sink, and for the same two
    # reasons: `workflow_outcome_records` is a direct `shop_id` tenant table
    # whose INSERT policy refuses an unscoped row (#1883), and a fresh
    # session committed on its own keeps the record durable independently of
    # whatever the run's own transaction does next -- including the crash
    # handler's rollback.
    outcome_recorder = runner_module.LedgerWriteOutcomeRecorder(
        _shop_scoped_session_factory(run.shop_id), shop_id=run.shop_id
    )

    runner = runner_module.WorkflowRunner(
        llm_service=(
            run_changes_module.RevertPlanner(revert_plan)
            if revert_plan
            else flow.planner
            if flow
            else content.planner
            if content
            # P16 (D25.8): Optimize Product's model calls stop over the shop's cap.
            else await _ops_cap_guarded(
                session,
                run.shop_id,
                composition_module.gated_llm_service(_default_llm_service(), llm_gate),
            )
        ),
        tool_executor=tool_executor,
        event_sink=event_sink,
        conversation_store=conversation_store,
        registry=registry,
        playbook=playbook,
        cancel_check=_make_cancel_check(sync_session, run.id),
        outcome_recorder=outcome_recorder,
        # #1382: the SAME guard instance the ToolExecutor got above. The
        # executor updates its basis; the runner mirrors that into
        # RunState.basis_snapshots so it survives the pause and is read back
        # by the `basis_snapshot=` seed a few lines up on the resume leg.
        concurrency_guard=concurrency_guard,
        # Fast track P16 (D25.4): the shop's OpenAI model override from Juli
        # Ops (default model otherwise); also what the run's cost is priced at.
        llm_config=await _ops_llm_config(session, run.shop_id),
        # P85 (D78.2): the real model's free text never reaches the seller --
        # no `assistant.text` / delta events (it replaced P61-C's streaming); its
        # status arrives as codes Juli words itself. The scripted planners
        # (revert, lever flow, content) speak only Juli's own copy and keep
        # their `assistant.text` lines.
        coded_narration=not (revert_plan or flow or content),
    )
    if content is not None:
        return content_driver_module.ContentRunner(runner, session=session, wiring=content)
    leg_runner: Any = runner
    if flow is not None:
        leg_runner = lever_flows_module.LeverFlowRunner(
            runner,
            session=session,
            wiring=flow,
            product_detail=_product_detail,
            schedule_recheck=_schedule_lever_flow_recheck,
        )
    if live_call is not None:
        return _LiveLegRunner(leg_runner, session, run_id=run.id, tool_call_id=str(live_call))
    return leg_runner


async def _open_llm_gate(session: AsyncSession, sync_session: Session, shop_id: uuid.UUID) -> Any:
    """The shop's OpenAI gate for one run leg (ADR-116 §5): rows of async calls go on
    the run's session (committed with the run), the synchronous image inspection's on
    the ledger session. Wiring tests pass a stand-in session: that gate grants nothing."""
    from juli_backend.services import llm_gate as llm_gate_module

    if not isinstance(session, AsyncSession):
        return llm_gate_module.OpenAIGate(shop_id=shop_id, granted=frozenset())
    return await llm_gate_module.open_gate(
        session,
        shop_id,
        sink=llm_gate_module.SessionCallLog(session),
        sync_sink=(
            llm_gate_module.SyncSessionCallLog(sync_session)
            if isinstance(sync_session, Session)
            else None
        ),
    )


async def _ops_cap_guarded(session: AsyncSession, shop_id: uuid.UUID, inner: Any) -> Any:
    if not isinstance(session, AsyncSession):  # wiring tests pass a stand-in session
        return inner
    from juli_backend.services import ops

    return await ops.cap_guarded(session, shop_id, inner)


async def _ops_llm_config(session: AsyncSession, shop_id: uuid.UUID) -> Any:
    """``LLMConfig`` with the shop's Juli Ops model override, if any (P16)."""
    from juli_backend.services import ops

    if not isinstance(session, AsyncSession):  # wiring tests pass a stand-in session
        return None
    return await ops.llm_config_for(session, shop_id)


def _schedule_lever_flow_recheck(run_id: uuid.UUID) -> None:
    """P10-B: look for the seller's promotion again in 30 minutes."""
    from juli_backend.services import lever_flows as lever_flows_module

    resume_lever_flow.apply_async(args=[str(run_id)], countdown=lever_flows_module.RECHECK_DELAY_S)


async def _next_sequence_number(session: AsyncSession, run_id: uuid.UUID) -> int:
    """Get the next sequence number for an event on this run.

    Used when emitting a terminal event after a crash. Mirrors the reaper's
    own logic (reaper.py::_next_sequence_number)."""
    result = await session.execute(
        select(func.coalesce(func.max(WorkflowRunEventRow.sequence_number), -1)).where(
            WorkflowRunEventRow.workflow_run_id == run_id
        )
    )
    return result.scalar_one() + 1


def _crash_terminal_session_factory(shop_id: uuid.UUID | None, run_id: uuid.UUID):
    """The session factory the crash handler writes its terminal event through.

    Scoped when there is a shop to scope to, and a plain factory when there is
    not — deliberately, and this is a correction to #1883's first attempt.

    That attempt made a missing `shop_id` an early `return`: no tenant, no
    write. It is the wrong trade in the one place it can possibly apply. This
    function exists so that a run cannot be stranded non-terminal (ADR-074
    decision 4, #1291); a crash handler that declines to record the crash it
    was called about has failed at the only thing it does, and it fails
    silently, in the exact situation where nobody is watching. It also stops
    the terminal event ever reaching the Redis channel the SSE endpoint
    subscribes to, which is #1396 reopened — every connected stream back on
    heartbeats forever while the run is already dead.

    So the unscoped path is attempted rather than skipped. On an RLS-governed
    connection with no tenant it will be refused, and that surfaces as
    `workflow_run_crash_terminal_event_emission_failed` with a traceback — a
    loud, diagnosable outcome, and strictly more than the nothing it replaced.
    On any connection that is not RLS-governed it simply works. Neither
    outcome is worse than declining to try.

    Every production call site — both task bodies below — passes a `shop_id`
    that is non-`None` by construction: they resolve it before they enter their
    own scope, and that scope refuses ahead of the `try` this handler is
    reached from. The unscoped branch is therefore for direct callers and for
    whatever the next one turns out to be.
    """
    if shop_id is None:
        logger.warning(
            "workflow_run_crash_terminal_event_unscoped",
            extra={
                "run_id": str(run_id),
                "reason": (
                    "no shop id was resolvable for this run; writing the terminal event "
                    "without a tenant scope rather than leaving the run non-terminal"
                ),
            },
        )
        return _ensure_session_factory()
    return _shop_scoped_session_factory(shop_id)


async def _emit_crash_terminal_event(
    session: AsyncSession,
    run_id: uuid.UUID,
    exc: BaseException | None = None,
    *,
    shop_id: uuid.UUID | None = None,
) -> None:
    """Emit a terminal `workflow.failed` event after a crash (issue #1291).

    Called when the task catches an exception anywhere in run/resume.
    Ensures the run ends in a terminal `failed` state with a proper
    `workflow.failed` event, not stranded in `queued` or `running` with
    no terminal event.

    The incoming session may be poisoned (transaction failed). Rollback and
    use a fresh session to write durably (NullPool via #871 makes this safe).

    #1883: that fresh session needs its own scope. Every row this function
    touches — `workflow_runs`, `workflow_run_events`, `action_cards` — is
    RLS-gated, so an unscoped fresh session reads the run as `None` and logs
    "skipped_run_not_found" for a row that plainly exists, leaving the run
    stranded exactly as the crash handler exists to prevent. `shop_id` comes
    from the caller, which resolved it before it entered its own scope.

    THE SCOPE IS BEST-EFFORT; THE WRITE IS NOT. #1883 first made a missing
    `shop_id` an early return, and that was the wrong trade — see
    `_crash_terminal_session_factory` above for why, and for what happens
    instead.
    """
    # Rollback the poisoned session to clear transaction state
    await session.rollback()

    # Get a fresh session to write the terminal state durably
    factory = _crash_terminal_session_factory(shop_id, run_id)
    async with factory() as fresh_session:
        try:
            run = await fresh_session.get(WorkflowRun, run_id)
            if run is None:
                logger.warning(
                    "workflow_run_crash_terminal_event_skipped_run_not_found",
                    extra={"run_id": str(run_id)},
                )
                return

            now = datetime.now(UTC)
            seq = await _next_sequence_number(fresh_session, run_id)

            # #1390: name the cause we observed, not a cause we assumed. This
            # used to hardcode WORKER_LOST for every exception, so a vendor 4xx
            # was indistinguishable from a process that actually died — and
            # WORKER_LOST is what an operator pages on.
            stop_reason = (
                classify_crash_stop_reason(exc) if exc is not None else StopReason.WORKER_LOST
            )

            event = WorkflowFailedEvent(
                workflow_run_id=run_id,
                sequence_number=seq,
                event_type="workflow.failed",
                timestamp=now,
                payload=WorkflowFailedPayload(
                    status=WorkflowRunStatus.FAILED,
                    stop_reason=stop_reason,
                ),
                v=1,
            )

            # Insert the event row
            row = WorkflowRunEventRow(
                id=uuid.uuid4(),
                workflow_run_id=event.workflow_run_id,
                sequence_number=event.sequence_number,
                event_type=event.event_type,
                timestamp=event.timestamp,
                payload=event.payload.model_dump(mode="json"),
                v=event.v,
            )
            fresh_session.add(row)

            # Update run status
            run.status = WorkflowRunStatus.FAILED.value
            run.stop_reason = stop_reason.value
            run.completed_at = now
            run.required_steps_completed = False

            # AC3: Auto-revert consumed action card for recoverability -- the
            # shared helper every terminal writer calls (fast track D47.5).
            await card_reactivation_module.reactivate_card_for_ended_run(
                fresh_session, run, WorkflowRunStatus.FAILED
            )
            # Fast track P60-1a: the card log's not_executed row (never raises).
            from juli_backend.services import card_events

            await card_events.record_run_outcome(
                fresh_session,
                run,
                status=WorkflowRunStatus.FAILED,
                stop_reason=stop_reason,
                occurred_at=now,
            )

            await fresh_session.commit()

            # #1396: the row is durably committed — now tell anyone watching.
            # Without this the terminal event never reaches the Redis channel
            # the SSE endpoint subscribes to, so every connected stream sits on
            # heartbeats forever while the run is already dead. Best-effort by
            # contract: the same helper PersistingEventSink.emit uses, so the
            # two paths cannot drift apart again.

            # #1396: the row is durably committed — now tell anyone watching.
            await publish_event_best_effort(_resolve_event_publisher(), event)

            logger.info(
                "workflow_run_crash_terminal_event_emitted",
                extra={"run_id": str(run_id), "stop_reason": stop_reason.value},
            )
        except Exception:
            logger.error(
                "workflow_run_crash_terminal_event_emission_failed",
                extra={"run_id": str(run_id)},
                exc_info=True,
            )


async def _capture_execution_baseline(run: WorkflowRun) -> None:
    """Fast track P23 (D30.1c): the run's ``execution`` baseline (from ``_load_context``).

    Its own shop-scoped session, committed on its own, so it can never touch the
    run's transaction; any failure is logged and the run goes on.
    """
    from juli_backend.models.history import PHASE_EXECUTION
    from juli_backend.services.product_history import capture_run_baseline

    try:
        async with _shop_scoped_session_factory(run.shop_id)() as baseline_session:
            await capture_run_baseline(
                baseline_session,
                shop_id=run.shop_id,
                workflow_run_id=run.id,
                product_id=run.product_id,
                phase=PHASE_EXECUTION,
                action_card_id=run.action_card_id,
            )
            await baseline_session.commit()
    except Exception:
        logger.warning(
            "run_execution_baseline_failed", extra={"run_id": str(run.id)}, exc_info=True
        )


async def _run_agent_workflow_async(run_id: str) -> None:
    factory = _ensure_session_factory()
    async with factory() as session:
        shop_id = await _resolve_run_shop_id(session, uuid.UUID(run_id))
        async with (
            with_sticky_shop_scope(session, shop_id),
            _scoped_ledger_session(shop_id) as sync_session,
        ):
            try:
                run, product = await _load_context(session, uuid.UUID(run_id))
                runner = await _construct_runner(session, sync_session, run, product)
                await runner.run(run.id, product_ref=product.tiktok_product_id)
                await session.commit()
            except Exception as exc:
                # Catch any crash and emit a terminal event so the run doesn't
                # stay stranded in queued/running with no terminal event (ADR-074
                # decision 4, issue #1291).
                run_uuid = uuid.UUID(run_id)
                logger.exception(
                    "workflow_run_crashed",
                    extra={"run_id": str(run_uuid)},
                    exc_info=True,
                )
                await _emit_crash_terminal_event(session, run_uuid, exc, shop_id=shop_id)


class _LiveLegRunner:
    """Wraps the runner of a resume leg that took its confirmed write live (P61-F).

    The leg stamps ``write_mode='live'`` before the vendor call (the one-time
    authorization is spent then). When the leg ends, ``write_mode`` stays ``live``
    only if the write reached the ledger (``composition.settle_live_write_mode``);
    a confirmed call that never reached TikTok (a concurrency conflict, a revert
    whose target changed) puts the run back to ``simulated``. It settles on the
    leg's own session, inside the transaction the task commits next, so it cannot
    wait on a row lock that same transaction holds. A leg that CRASHES is not
    settled: nothing can prove the vendor call did not happen, so the run stays
    ``live`` (the honest side of an unknown).
    """

    def __init__(self, inner: Any, session: AsyncSession, *, run_id: uuid.UUID, tool_call_id: str):
        self._inner = inner
        self._session = session
        self._run_id = run_id
        self._tool_call_id = tool_call_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def resume(self, workflow_run_id: uuid.UUID, *, approved: bool) -> Any:
        from juli_backend.services.agent import composition as composition_module

        result = await self._inner.resume(workflow_run_id, approved=approved)
        await composition_module.settle_live_write_mode(
            self._session, run_id=self._run_id, tool_call_id=self._tool_call_id
        )
        return result


async def _resume_agent_workflow_async(run_id: str, *, approved: bool) -> None:
    factory = _ensure_session_factory()
    async with factory() as session:
        shop_id = await _resolve_run_shop_id(session, uuid.UUID(run_id))
        async with (
            with_sticky_shop_scope(session, shop_id),
            _scoped_ledger_session(shop_id) as sync_session,
        ):
            try:
                run, product = await _load_context(session, uuid.UUID(run_id))
                runner = await _construct_runner(
                    session, sync_session, run, product, resume_approved=approved
                )
                await runner.resume(run.id, approved=approved)
                await session.commit()
            except Exception as exc:
                # Same crash handling as run_agent_workflow (issue #1291).
                run_uuid = uuid.UUID(run_id)
                logger.exception(
                    "workflow_resume_crashed",
                    extra={"run_id": str(run_uuid)},
                    exc_info=True,
                )
                await _emit_crash_terminal_event(session, run_uuid, exc, shop_id=shop_id)


async def _resume_lever_flow_async(run_id: str) -> None:
    """Continue a run waiting on the seller (fast track P10-B): the photo arrived,
    or "Tôi đã áp dụng" / a scheduled re-check. Same shell as the other two."""
    factory = _ensure_session_factory()
    async with factory() as session:
        shop_id = await _resolve_run_shop_id(session, uuid.UUID(run_id))
        async with (
            with_sticky_shop_scope(session, shop_id),
            _scoped_ledger_session(shop_id) as sync_session,
        ):
            try:
                run, product = await _load_context(session, uuid.UUID(run_id))
                runner = await _construct_runner(session, sync_session, run, product)
                await runner.resume_after_external_wait(run.id)
                await session.commit()
            except Exception as exc:
                run_uuid = uuid.UUID(run_id)
                logger.exception(
                    "lever_flow_resume_crashed",
                    extra={"run_id": str(run_uuid)},
                    exc_info=True,
                )
                await _emit_crash_terminal_event(session, run_uuid, exc, shop_id=shop_id)


def run_agent_workflow_sync(run_id: str) -> None:
    asyncio.run(_run_agent_workflow_async(run_id))


def resume_agent_workflow_sync(run_id: str, approved: bool) -> None:
    asyncio.run(_resume_agent_workflow_async(run_id, approved=approved))


@celery_app.task(name="juli_backend.run_agent_workflow", acks_late=True, max_retries=1)
def run_agent_workflow(run_id: str) -> None:
    """Run (or continue) an agent workflow run outside the HTTP request cycle."""
    run_agent_workflow_sync(run_id)


@celery_app.task(name="juli_backend.resume_agent_workflow", acks_late=True, max_retries=1)
def resume_agent_workflow(run_id: str, approved: bool) -> None:
    """Resume a `waiting_approval` run with an approval decision (ADR-073
    decisions 1 and 5; issue #1123's `WorkflowRunner.resume`).

    Enqueued by the confirmation-authorization endpoint (P9 / #W4-A) -- this
    task only carries the already-made `approved` decision through to the
    runner; it does not itself validate or authorize it.
    """
    resume_agent_workflow_sync(run_id, approved=approved)


def resume_lever_flow_sync(run_id: str) -> None:
    asyncio.run(_resume_lever_flow_async(run_id))


@celery_app.task(name="juli_backend.resume_lever_flow", acks_late=True, max_retries=1)
def resume_lever_flow(run_id: str) -> None:
    """Continue a cover-image / promotion run waiting on the seller (P10-B).

    Enqueued by ``POST /v1/demo/runs/{id}/photo`` and ``/applied``, and by the
    run itself 30 minutes after a promotion was not found yet. A run that is no
    longer waiting is left alone (``LeverFlowRunner`` logs and returns).
    """
    resume_lever_flow_sync(run_id)
