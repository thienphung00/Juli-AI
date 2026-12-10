"""`ToolExecutor` — the dispatch seam `WorkflowRunner` calls after validating a
`ToolCallBlock`'s params against the target `ToolSpec.input_model` (ADR-073
decision 1, issue #1119 / AGT-W3A).

`WorkflowRunner` (`core.py`) owns allowlist enforcement (registry + active
`Playbook`) and `input_model` validation *before* ever reaching this seam —
by the time `ToolExecutor.execute` is called, the tool name is known-good and
`params` is an already-validated `input_model` instance. This module's whole
job is narrower: resolve the target handler and its marketplace resources,
build the tool context from **server-held run state bound at construction
time** — never from `params`, and never from anything the LLM supplied —
call the handler, and hand back a plain JSON-safe mapping. `WorkflowRunner`
is what runs that mapping through `guard_inbound_tool_result`
(`sanitize/chokepoints.py`) before it reaches the conversation; this seam
does not call the guard itself, exactly as `product.py`'s module docstring
describes the boundary.

**Dispatch is domain-first (issue #1704, W9-A/P-SHARED-4, spec P0-3).**
`execute` used to fall through a literal if/elif over three module-level
dicts imported at the top of this file — `TERMINAL_TOOL_HANDLERS`, then
`PRODUCT_READ_TOOL_HANDLERS` for a READ, else `PRODUCT_WRITE_TOOL_HANDLERS`
— and hard-built a `ProductToolContext(product_id=...)` for every one of
them. A tool that was not about a product had nowhere to live. Now every
`ToolSpec` names a `domain`; `tools/domain_registry.py` resolves that name
to a `ToolDomain`; the domain owns its handler table, the subject kinds it
acts on, and the rule that turns the subject-generic
`ToolContext` into whatever its handlers take. `DomainToolExecutor` below is
the subject-generic half. `ProductToolExecutor` is what it always was — the
executor bound to one run's product identity — and is now one domain's
specialization of it rather than the only shape an executor can have.

The refactor is behaviour-preserving by construction: the product domain's
handler table is the union of the same two dicts (`tools/product_domain.py`,
which asserts at import that their key sets are disjoint, so keying on the
name alone cannot reach a different handler than keying on name *and*
classification did), and the terminal domain declares `takes_resources =
False`, which reproduces exactly the old "terminal tools are checked first
and never touch `read_resources`" branch order.

**Why the bound context is constructor state, not `RunState`.** `RunState`
(`state.py`, #1118) does not carry `product_id`/`sku_refs`/
`staged_image_uri`/`pending_image_bytes` — those fields live on
`ProductToolContext` itself, and `state.py` is explicitly not writable by
this slice. `ProductToolExecutor` is built once per run with the run's bound
product identity already resolved (by whatever constructs the runner for a
given `workflow_runs` row), so every `execute` call this run makes reflects
that identity, never a value an agent could spoof through
`ToolCallBlock.arguments`. The same rule governs the run's `subject`: it is
`RunSubject` state threaded in at construction, never read from `params`.

**Idempotency-ledger routing (ADR-073 decision 3, issue #1121 / AGT-W3A).**
`DomainToolExecutor` optionally takes a `ledger` (`ledger.py`'s
`ToolExecutionLedger`) and the run's `workflow_run_id`. When both are
supplied *and* a caller passes `tool_call_id` to `execute` *and* the target
tool is `WRITE`-classified, dispatch routes through
`ToolExecutionLedger.execute_write` instead of calling the handler
directly — `READ` calls never take this branch regardless of whether a
ledger is configured, which is the whole of how "reads skip the ledger
entirely" holds. `ledger`/`workflow_run_id` default to `None` and
`tool_call_id` defaults to `None` so every pre-existing call site
(`core.py`'s `self._tool_executor.execute(tool_name=..., params=...)`,
and every test in `test_agent_runner_tool_executor.py` predating this
slice) keeps calling the handler directly, byte-for-byte as before —
this is an additive, opt-in extension, not a signature break.

`verify_applied` is passed as `None` from this wiring: a real per-operation
read-back check (re-read the product/price and compare against the
intended mutation) needs marketplace read access this module already has
in principle, but authoring that comparison logic per tool is `tools/`
domain logic this issue's boundary explicitly reserves for a later slice
(`#1122`, basis-hash compare-before-write, builds the same read-and-compare
machinery). Until that lands, any `in_flight`/`failed` row this
`ProductToolExecutor` encounters on a real retry fails closed
(`ToolExecutionUnrecoverableError`) rather than guessing — the safe default
`ledger.py` already implements for `verify_applied=None`, not a gap this
module papers over.

**Basis-hash concurrency routing (ADR-073 decision 4, issue #1122 /
AGT-W3A).** `ProductToolExecutor` optionally takes a `concurrency_guard`
(`concurrency.py`'s `ConcurrencyGuard`). When supplied and the target tool
is one `FIELD_SCOPE_BY_OPERATION` names, `execute` re-reads the product via
`write_resources.products.get_details` and runs
`ConcurrencyGuard.check_before_write` **before** the ledger-gated/direct
dispatch below ever runs — a `ConcurrencyConflict` short-circuits `execute`
entirely, returning the sanitized `{"conflict": True, "current_values":
...}` payload directly, so neither the handler nor the ledger nor any
vendor write call is ever reached (zero vendor calls on a mismatch,
ADR-073 decision 4: "rejected before signing"). A `ConcurrencyMatch` falls
through to dispatch unchanged; a second same-operation mismatch raises
`ConcurrencyExhaustedError` straight out of `execute` — this module never
catches it itself, mirroring `ToolExecutionUnrecoverableError`'s
propagation. Both are caught by the caller: `WorkflowRunner` (`core.py`,
issue #1172) wraps both of its `ToolExecutor.execute` call sites
(`_dispatch_tool_call` and `resume`) and translates whichever of the two
propagates into a graceful terminal run — `stop_reason=concurrency_conflict`
/ `tool_error_unrecoverable` respectively, via the same `workflow.failed`
machinery every other terminal reason uses. `get_product_information`
READ dispatch additionally re-reads the product once more to call
`ConcurrencyGuard.record_basis` — the "captured when the agent reads the
product" half of decision 4 — and a successful WRITE dispatch refreshes the
basis again afterward (`concurrency.py`'s module docstring, "Post-write
basis refresh", explains why). All three of those live on
`ProductToolExecutor` as overrides of `DomainToolExecutor`'s three empty
dispatch hooks (`_before_dispatch`, `_after_read_dispatch`,
`_after_dispatch`): they read `self._product_id` and
`write_resources.products`, which are product-domain facts, and a
subject-generic executor must not carry them. `concurrency_guard` defaults
to `None`, so every pre-existing call site and test keeps behaving
byte-for-byte as before — additive and opt-in, exactly like the ledger
routing above.

**Reachability (issue #1145).** `core.py` now threads `block.call_id` /
the pending call's `call_id` into every `execute` call as `tool_call_id`
(both `_dispatch_tool_call` and `resume`), so a WRITE call dispatched
through a `ProductToolExecutor` constructed with `ledger` +
`workflow_run_id` genuinely reaches `ToolExecutionLedger.execute_write`,
and one constructed with `concurrency_guard` genuinely reaches
`ConcurrencyGuard.check_before_write` — both were structurally
unreachable before this. `core.py` still never constructs either
collaborator itself; that construction is the Celery task shell's job
(`workers/tasks/agent_workflow.py`'s `_construct_runner`), which #1145
also wires up. Whether that task shell can reach *real* marketplace
credentials to populate `read_resources`/`write_resources` is a separate,
still-open question — see that module's own docstring.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel

from juli_backend.integrations.tiktok import (
    ProductionReadResources,
    ProductionWriteResources,
    SandboxWriteResources,
)
from juli_backend.services.agent.runner.concurrency import (
    FIELD_SCOPE_BY_OPERATION,
    ConcurrencyConflict,
    ConcurrencyGuard,
    extract_mutable_fields,
)
from juli_backend.services.agent.runner.ledger import (
    ToolExecutionLedger,
    ToolExecutionRequestPayload,
)
from juli_backend.services.agent.runner.write_capture import (
    LISTING_OPERATION,
    RECORDED_OPERATIONS,
    ApprovedBeforeChangedError,
    ReadBackRefusalAudit,
    RevertTargetChangedError,
    WriteValueRecorder,
    changed_fields,
    diff_write,
    field_values,
)
from juli_backend.services.agent.tools import ToolClassification, ToolRegistry, ToolSpec
from juli_backend.services.agent.tools.domain_registry import get_tool_domain
from juli_backend.services.agent.tools.domains import (
    PRODUCT_DOMAIN,
    RunSubject,
    ToolContext,
)
from juli_backend.services.agent.tools.product import (
    GET_PRODUCT_DIAGNOSES_SPEC,
    ProductToolContext,
    sku_ref_map,
)
from juli_backend.services.agent.tools.product_write import (
    UPDATE_PRODUCT_LISTING_SPEC,
    UpdateProductListingInput,
    UpdateProductPriceInput,
    cover_replaced_image_uris,
)


class ToolExecutionError(RuntimeError):
    """Raised when a tool resolves against the registry but cannot be run on
    this executor — today, when the call needs a marketplace resource bundle
    the executor was constructed without.

    A wiring defect, never a normal runtime outcome — the playbook allowlist
    and registry lookup `WorkflowRunner` performs before calling `execute`
    are what keep an ordinary bad tool name from ever reaching this far.

    Since #1704, the *other* wiring defect this used to cover — a `ToolSpec`
    registered without a matching handler entry — is raised by
    `tools/domains.py` instead, as `ToolNotInDomainError` (the tool names a
    domain that registers no handler for it) or `UnregisteredToolDomainError`
    (the tool names a domain nothing registers). Those are deliberately not
    subclasses of this class: they live in `tools/`, which `runner/` imports,
    and the reverse edge would be a cycle. Both are `RuntimeError`s like this
    one, so a caller catching `RuntimeError` is unaffected.
    """


@runtime_checkable
class ToolExecutor(Protocol):
    """One `execute`-shaped seam, structurally typed (the `LLMService`/
    `EventSink` pattern) so `WorkflowRunner` and any concrete implementation
    (this module's `ProductToolExecutor`, or a test spy) each satisfy it
    independently, with no shared base class.

    `params` arrives already validated against the target `ToolSpec`'s
    `input_model` — `execute` never re-validates raw LLM arguments. The
    return value is a plain JSON-safe mapping (the handler's declared
    `output_model` instance, dumped) — not yet run through
    `guard_inbound_tool_result`; that is the caller's job.

    #1704 did not touch this signature: the domain registry sits *behind*
    this Protocol, so `runner/core.py` and every other caller are unchanged.
    """

    def execute(
        self, *, tool_name: str, params: BaseModel, tool_call_id: str | None = None
    ) -> Mapping[str, Any]: ...


class DomainToolExecutor:
    """The subject-generic `ToolExecutor` (#1704): resolve the tool's domain,
    let the domain build the context its handlers take, dispatch.

    Holds only what is true of every domain — the registry, the run's
    subject, the two already-guarded marketplace resource bundles, and the
    ledger wiring — and knows nothing about products. A domain-bound
    subclass supplies its own bound state through `_binding` and its own
    pre/post-dispatch behaviour through the three hooks below;
    `ProductToolExecutor` is the one this slice ships.

    `read_resources`/`write_resources` are already-built, already-guarded
    marketplace resource bundles (`ProductionReadResources`/
    `SandboxWriteResources` — `integrations/tiktok/factories.py`); building
    those from real shop credentials is not this seam's job. Either may be
    left `None` when a run only ever needs the other side (e.g. a read-only
    scripted scenario never needs `write_resources`) — `execute` raises
    plainly if a call needs the missing side.
    """

    def __init__(
        self,
        *,
        registry: ToolRegistry,
        subject: RunSubject,
        read_resources: ProductionReadResources | SandboxWriteResources | None = None,
        write_resources: SandboxWriteResources | ProductionWriteResources | None = None,
        ledger: ToolExecutionLedger | None = None,
        workflow_run_id: uuid.UUID | None = None,
        concurrency_guard: ConcurrencyGuard | None = None,
    ) -> None:
        self._registry = registry
        self._subject = subject
        self._read_resources = read_resources
        self._write_resources = write_resources
        self._ledger = ledger
        self._workflow_run_id = workflow_run_id
        self._concurrency_guard = concurrency_guard
        self._current_call: tuple[str | None, BaseModel | None] = (None, None)

    @property
    def subject(self) -> RunSubject:
        """The run's subject, as every tool context this executor builds
        carries it. Read-only: a run's subject is decided at approval
        (#1702) and never moves mid-run."""
        return self._subject

    # --- hooks a domain-bound subclass may override ---------------------------

    def _binding(self) -> Any:
        """The domain-specific bound state to put on `ToolContext.binding`.

        `None` for a domain whose handlers need nothing beyond the subject.
        Called once per dispatch, so a subclass may rebuild it from mutable
        constructor state.
        """
        return None

    def _build_request_payload(
        self, *, tool_name: str, params: BaseModel
    ) -> ToolExecutionRequestPayload | None:
        """The `payload_json` the ledger persists for a WRITE, or `None`.

        Domain-specific by nature (it names the subject the mutation
        targets), so the generic executor contributes nothing and the
        `ToolExecution` row keeps its model default (`"{}"`).
        """
        return None

    def _before_dispatch(self, *, tool_name: str, spec: ToolSpec) -> Mapping[str, Any] | None:
        """Runs before the ledger-gated/direct dispatch.

        Returning a mapping short-circuits `execute` with that payload and
        the handler is never called; returning `None` falls through.
        """
        return None

    def _after_read_dispatch(self, *, tool_name: str) -> None:
        """Runs after a READ handler returns, inside the dispatch."""

    def _after_dispatch(self, *, tool_name: str, spec: ToolSpec) -> None:
        """Runs after a successful dispatch, ledger-gated or direct."""

    def _after_refused_write(self) -> None:
        """Runs instead of `_after_dispatch` when a WRITE returned ``ok: false`` (P64)."""

    # --- pre-confirmation check (P64) ------------------------------------------

    def _proposal_binding(self, *, tool_name: str) -> Any:
        """The binding a resolver / precheck sees for `tool_name` (P76-6).

        `_binding()` by default; the product executor adds what the run has read so far
        (the product detail, TikTok's flagged codes) without changing what handlers see.
        """
        return self._binding()

    def _proposal_context(self, *, tool_name: str) -> tuple[Any, Any] | None:
        """`(resources, bound context)` for a proposal hook, or `None` when the domain
        needs resources this executor lacks. Read bundle first (never writes)."""
        spec = self._registry.get(tool_name)
        domain = get_tool_domain(spec.domain)
        resources = (
            self._read_resources if self._read_resources is not None else self._write_resources
        )
        if domain.takes_resources and resources is None:
            return None
        context = ToolContext(
            subject=self._subject,
            resources=resources,
            binding=self._proposal_binding(tool_name=tool_name),
        )
        return resources, domain.context_for(context)

    def resolve_proposal(
        self, *, tool_name: str, params: BaseModel
    ) -> tuple[BaseModel | None, Mapping[str, Any] | None]:
        """The domain's resolution of a CONFIRM proposal (P76-6), before the normalizer.

        `(new_params, None)` when the resolver rewrote the proposal (edit operations
        applied to the current listing), `(None, refusal)` when it refused it (the
        refusal's dumped model), `(None, None)` when there is nothing to resolve.
        Read-only.
        """
        spec = self._registry.get(tool_name)
        resolver = get_tool_domain(spec.domain).resolvers.get(tool_name)
        if resolver is None:
            return None, None
        bound = self._proposal_context(tool_name=tool_name)
        if bound is None:
            return None, None
        resources, context = bound
        resolution = resolver(resources, context, params)
        if resolution is None:
            return None, None
        if resolution.refusal is not None:
            return None, resolution.refusal.model_dump(mode="json")
        return resolution.params, None

    def normalize_proposal(self, *, tool_name: str, params: BaseModel) -> BaseModel | None:
        """The domain's rewrite of a CONFIRM proposal (P69: the filtered listing text), or
        `None` when it has no normalizer or nothing changes. Pure; runs before `precheck`."""
        spec = self._registry.get(tool_name)
        normalizer = get_tool_domain(spec.domain).normalizers.get(tool_name)
        return None if normalizer is None else normalizer(params)

    def precheck(self, *, tool_name: str, params: BaseModel) -> Mapping[str, Any] | None:
        """The domain's read-only check of a CONFIRM proposal, before the pause.

        `None` when the domain registers no check for `tool_name` or the check
        passes; else the refusal's dumped model (`error_code`, `summary_vi`,
        `model_hint`). Uses the read bundle (the write bundle when only that one
        exists); never writes, never touches the ledger.
        """
        spec = self._registry.get(tool_name)
        check = get_tool_domain(spec.domain).prechecks.get(tool_name)
        if check is None:
            return None
        bound = self._proposal_context(tool_name=tool_name)
        if bound is None:
            return None
        resources, context = bound
        refusal = check(resources, context, params)
        return None if refusal is None else refusal.model_dump(mode="json")

    # --- dispatch -------------------------------------------------------------

    def execute(
        self, *, tool_name: str, params: BaseModel, tool_call_id: str | None = None
    ) -> Mapping[str, Any]:
        spec = self._registry.get(tool_name)
        # P8-C: the dispatch hooks below take no call arguments (their
        # signatures predate the before/after capture), so the call they belong
        # to is held here for the duration of this `execute`.
        self._current_call = (tool_call_id, params)

        def _dispatch() -> Mapping[str, Any]:
            # Resolved inside the dispatch, not before the guard below, so a
            # wiring defect surfaces at exactly the point the pre-#1704
            # if/elif would have raised — after the concurrency check, and
            # inside the ledger's `perform` when one is configured.
            domain = get_tool_domain(spec.domain)
            handler = domain.handler_for(tool_name)
            # Domain grounds first: a run bound to a subject this domain does
            # not act on is refused by name here, BEFORE the resource
            # selection below could refuse it for the unrelated reason that
            # this executor happens to carry no bundle.
            domain.check_subject(self._subject)

            if not domain.takes_resources:
                resources: Any = None
            elif spec.classification is ToolClassification.READ:
                if self._read_resources is None:
                    raise ToolExecutionError(
                        f"Tool {tool_name!r} requires read_resources, but this "
                        f"{type(self).__name__} was constructed without them."
                    )
                resources = self._read_resources
            else:
                if self._write_resources is None:
                    raise ToolExecutionError(
                        f"Tool {tool_name!r} requires write_resources, but this "
                        f"{type(self).__name__} was constructed without them."
                    )
                resources = self._write_resources

            context = ToolContext(
                subject=self._subject, resources=resources, binding=self._binding()
            )
            result = handler(resources, domain.context_for(context), params)

            if domain.takes_resources and spec.classification is ToolClassification.READ:
                self._after_read_dispatch(tool_name=tool_name)

            return result.model_dump(mode="json")

        short_circuit = self._before_dispatch(tool_name=tool_name, spec=spec)
        if short_circuit is not None:
            return short_circuit

        # ADR-073 decision 3 (#1121): WRITE calls route through the ledger
        # only when the caller opted in with all three of ledger,
        # workflow_run_id, and tool_call_id — see module docstring. READ
        # calls never take this branch, satisfying "reads skip the ledger
        # entirely" unconditionally.
        if (
            spec.classification is ToolClassification.WRITE
            and self._ledger is not None
            and self._workflow_run_id is not None
            and tool_call_id is not None
        ):
            result = self._ledger.execute_write(
                workflow_run_id=self._workflow_run_id,
                tool_call_id=tool_call_id,
                operation=tool_name,
                perform=_dispatch,
                verify_applied=None,
                request_payload=self._build_request_payload(tool_name=tool_name, params=params),
            )
        else:
            result = _dispatch()

        if spec.classification is ToolClassification.WRITE and result.get("ok") is False:
            # P64: TikTok refused the write -- no after-values to capture (a
            # listing edit's after-value falls back to the intended values, which
            # would record a change that never happened) and no basis to refresh.
            self._after_refused_write()
            return result

        self._after_dispatch(tool_name=tool_name, spec=spec)

        return result


class ProductToolExecutor(DomainToolExecutor):
    """The product domain's `DomainToolExecutor`: Optimize Product's seven
    product READ/WRITE capabilities (`tools/product.py`,
    `tools/product_write.py`), constructor-bound to one run's product
    identity, plus the terminal tools any run may call.

    Its subject is `('product', product_id)` unless the caller passes a
    `subject` explicitly. The default exists because the only construction
    site in production (`workers/tasks/agent_workflow.py::_construct_runner`)
    binds the run's product and does not yet read the run row's own
    `subject_type`/`subject_ref` — threading those through is #1710's, which
    shares this module; the `subject=` keyword is the seam it needs and is
    already honoured here.
    """

    def __init__(
        self,
        *,
        registry: ToolRegistry,
        read_resources: ProductionReadResources | SandboxWriteResources | None = None,
        write_resources: SandboxWriteResources | ProductionWriteResources | None = None,
        product_id: str,
        sku_refs: Mapping[str, str] | None = None,
        staged_image_uri: str | None = None,
        pending_image_bytes: bytes | None = None,
        image_inspector: Any | None = None,
        product_detail: Mapping[str, Any] | None = None,
        ledger: ToolExecutionLedger | None = None,
        workflow_run_id: uuid.UUID | None = None,
        concurrency_guard: ConcurrencyGuard | None = None,
        subject: RunSubject | None = None,
        write_value_recorder: WriteValueRecorder | None = None,
        restore_main_image_uris: tuple[str, ...] | None = None,
        revert_expected: Mapping[str, Any] | None = None,
        on_image_staged: Callable[[str], None] | None = None,
        revert_expected_hashes: Mapping[str, str | None] | None = None,
        banned_terms: Sequence[str] = (),
        discount_rules: Mapping[str, Any] | None = None,
        approved_before: Mapping[str, Any] | None = None,
        approved_before_hashes: Mapping[str, str | None] | None = None,
        approved_tool_name: str | None = None,
        on_read_back_refused: ReadBackRefusalAudit | None = None,
        card_evidence: Sequence[tuple[str, str]] = (),
    ) -> None:
        super().__init__(
            registry=registry,
            subject=subject or RunSubject(subject_type=PRODUCT_DOMAIN, subject_ref=product_id),
            read_resources=read_resources,
            write_resources=write_resources,
            ledger=ledger,
            workflow_run_id=workflow_run_id,
            concurrency_guard=concurrency_guard,
        )
        self._product_id = product_id
        # B9 (UnresolvedSkuRefError on every production price write): `None` = derive the
        # closed map from the run's own product read at dispatch (`_bound_sku_refs`); an
        # explicit map, even an empty one, is used as given.
        self._sku_refs = dict(sku_refs) if sku_refs is not None else None
        self._staged_image_uri = staged_image_uri
        self._pending_image_bytes = pending_image_bytes
        # #1208: the vision collaborator `inspect_product_image` uses. Optional
        # so every existing construction site keeps working; the handler reports
        # `inspected=False` when absent rather than failing the run.
        self._image_inspector = image_inspector
        # #1389: raw product detail from get_product_information, threaded
        # forward so update_product_listing can derive required fields without
        # a second vendor call. Comes from RunState on the resume leg.
        self._product_detail = product_detail
        # P8-C (ADR-109 d.9): before/after capture around every recorded WRITE,
        # and -- on a "Hoàn tác" run only -- the image list to restore and the
        # after-values the live listing must still hold before restoring.
        self._write_value_recorder = write_value_recorder
        self._restore_main_image_uris = restore_main_image_uris
        self._revert_expected = dict(revert_expected) if revert_expected else None
        # P60-1b (ADR-107 am. §9): Juli's after-hashes; the check compares them first.
        self._revert_expected_hashes = dict(revert_expected_hashes or {})
        self._before_raw: Mapping[str, Any] | None = None
        self._before_read_at: datetime | None = None
        # P10-B (contract §4): told the URI `upload_product_image` staged; the
        # executor attaches it in this leg, the callback keeps it for the next.
        self._on_image_staged = on_image_staged
        # P64 (D73.5): the shop's banned terms, for the pre-confirmation check.
        self._banned_terms = tuple(banned_terms)
        # P65 (D74): the discount range of a create_promotion run (its opening context).
        self._discount_rules = dict(discount_rules) if discount_rules else None
        # ADR-116 §6 (D76): on a LIVE leg only, the "before" the shop member approved for
        # the confirmed tool -- the read immediately before that write must still show it.
        self._approved_before = dict(approved_before) if approved_before is not None else None
        self._approved_before_hashes = dict(approved_before_hashes or {})
        self._approved_tool_name = approved_tool_name
        self._on_read_back_refused = on_read_back_refused
        # P76-6: TikTok's diagnosis codes for this product, kept from this leg's
        # `get_product_diagnoses` read (`None` until read) for the listing proposal.
        self._flagged_codes: tuple[str, ...] | None = None
        # P79: the action card's own evidence codes, `(code, source tag)`.
        self._card_evidence = tuple(card_evidence)

    def _binding(self) -> ProductToolContext:
        """The `ProductToolContext` the product domain unwraps and hands to
        its handlers (`tools/product_domain.py::bind_product_context`).

        Built per dispatch from constructor-bound state, exactly as the
        pre-#1704 `_dispatch` built it inline — never from `params`.
        """
        return ProductToolContext(
            product_id=self._product_id,
            sku_refs=self._bound_sku_refs(),
            staged_image_uri=self._staged_image_uri,
            pending_image_bytes=self._pending_image_bytes,
            image_inspector=self._image_inspector,
            product_detail=self._product_detail,
            restore_main_image_uris=self._restore_main_image_uris,
            on_image_staged=self._image_staged,
            banned_terms=self._banned_terms,
            discount_rules=self._discount_rules,
            reverting=self._revert_expected is not None,
            # P79: the product read lists the codes an edit may cite (TikTok's, once read).
            flagged_codes=self._flagged_codes,
            card_evidence=self._card_evidence,
        )

    def _bound_sku_refs(self) -> dict[str, str]:
        """The run's closed `sku_ref` map (B9). Built from the product read the model saw
        the refs in: the detail `get_product_information` captured on this leg (the
        concurrency guard's), else the one the constructor got from
        `RunState.product_detail` -- the resume leg after the CONFIRM pause (#1389). The
        constructor's own detail wins, as it does for the listing body: on a resume leg it
        is the read the paused call was made against."""
        if self._sku_refs is not None:
            return self._sku_refs
        detail = self._product_detail
        if detail is None and self._concurrency_guard is not None:
            detail = self._concurrency_guard.get_product_detail()
        return sku_ref_map(detail)

    def _proposal_binding(self, *, tool_name: str) -> ProductToolContext:
        """P76-6: a listing proposal is resolved and checked against what the run read.

        The product detail `get_product_information` captured (the concurrency basis)
        when the constructor got none -- the first leg -- and the TikTok-flagged codes
        this leg's `get_product_diagnoses` returned (`None` when it was not called; the
        resolver then reads them itself, only if an op needs them).
        """
        binding = self._binding()
        if tool_name != UPDATE_PRODUCT_LISTING_SPEC.name:
            return binding
        detail = binding.product_detail
        if detail is None and self._concurrency_guard is not None:
            detail = self._concurrency_guard.get_product_detail()
        return replace(binding, product_detail=detail, flagged_codes=self._flagged_codes)

    def execute(
        self, *, tool_name: str, params: BaseModel, tool_call_id: str | None = None
    ) -> Mapping[str, Any]:
        result = super().execute(tool_name=tool_name, params=params, tool_call_id=tool_call_id)
        if tool_name == GET_PRODUCT_DIAGNOSES_SPEC.name:
            # P76-6: the codes the model read are the codes its edits may cite. P79: an
            # unavailable read is "not read" (`None`), never "TikTok flagged nothing".
            self._flagged_codes = (
                None
                if result.get("unavailable")
                else tuple(
                    str(entry["code"])
                    for entry in result.get("codes") or []
                    if isinstance(entry, Mapping) and entry.get("code")
                )
            )
        return result

    def _image_staged(self, uri: str) -> None:
        self._staged_image_uri = uri
        if self._on_image_staged is not None:
            self._on_image_staged(uri)

    def _captures_write(self, *, tool_name: str, spec: ToolSpec) -> bool:
        return (
            spec.classification is ToolClassification.WRITE
            and tool_name in RECORDED_OPERATIONS
            and self._write_resources is not None
            and (self._write_value_recorder is not None or self._revert_expected is not None)
        )

    def _intended_values(self, tool_name: str) -> dict[str, Any]:
        """The values this call sends, for the after-value fallback (write_capture)."""
        _call_id, params = self._current_call
        if tool_name != LISTING_OPERATION or not isinstance(params, UpdateProductListingInput):
            return {}
        intended: dict[str, Any] = {"title": params.title, "description": params.description}
        if params.attach_staged_image and self._staged_image_uri:
            intended["main_images"] = cover_replaced_image_uris(
                self._staged_image_uri, self._product_detail
            )
        elif self._restore_main_image_uris:
            intended["main_images"] = list(self._restore_main_image_uris)
        return intended

    def _is_scoped_write(self, *, tool_name: str, spec: ToolSpec) -> bool:
        return (
            spec.classification is ToolClassification.WRITE
            and tool_name in FIELD_SCOPE_BY_OPERATION
            and self._concurrency_guard is not None
            and self._write_resources is not None
        )

    def _before_dispatch(self, *, tool_name: str, spec: ToolSpec) -> Mapping[str, Any] | None:
        """ADR-073 decision 4 (#1122): a scoped WRITE with a configured
        concurrency_guard is checked *before* the ledger-gated/direct
        dispatch ever runs. A conflict short-circuits `execute` entirely —
        the dispatch (and therefore the ledger and any vendor write call) is
        never reached, which is the whole of how "rejected before signing,
        zero vendor calls" holds. A second same-operation mismatch raises
        `ConcurrencyExhaustedError` out of `execute`, uncaught here
        (mirroring `ToolExecutionUnrecoverableError`'s propagation) —
        `WorkflowRunner` (`core.py`) is what catches it and translates it
        into a terminal `stop_reason=concurrency_conflict` run (#1172)."""
        raw: Mapping[str, Any] | None = None
        self._before_raw = None
        if self._captures_write(tool_name=tool_name, spec=spec):
            assert self._write_resources is not None  # narrowed by _captures_write
            # P8-C: the "before" read, immediately before the write.
            self._before_read_at = datetime.now(UTC).replace(tzinfo=None)
            raw = self._write_resources.products.get_details(self._product_id)
            self._before_raw = raw
            if self._revert_expected is not None:
                # S-FR-8: a revert restores only what still holds Juli's write.
                changed = changed_fields(
                    tool_name,
                    live=field_values(tool_name, raw),
                    expected=self._revert_expected,
                    expected_hashes=self._revert_expected_hashes,
                )
                if changed:
                    raise RevertTargetChangedError(operation=tool_name, fields=changed)
        if self._approved_before is not None and spec.classification is ToolClassification.WRITE:
            raw = self._check_approved_before(tool_name=tool_name, raw=raw)
        if not self._is_scoped_write(tool_name=tool_name, spec=spec):
            return None
        assert self._write_resources is not None  # narrowed by _is_scoped_write
        assert self._concurrency_guard is not None
        if raw is None:
            raw = self._write_resources.products.get_details(self._product_id)
        check = self._concurrency_guard.check_before_write(
            operation=tool_name, current_fields=extract_mutable_fields(raw)
        )
        if isinstance(check, ConcurrencyConflict):
            return dict(check.payload)
        return None

    def _check_approved_before(
        self, *, tool_name: str, raw: Mapping[str, Any] | None
    ) -> Mapping[str, Any]:
        """ADR-116 §6 (D76; D11-1 enforcing): on a live leg, the write goes ahead only
        if it is the approved tool and the shop, read now, still shows the approved
        "before". Otherwise the refusal is audited and the run ends; nothing is sent."""
        assert self._approved_before is not None
        if self._write_resources is None:
            raise ToolExecutionError(f"Tool {tool_name!r} requires write_resources")
        changed: list[str] = []
        if tool_name != self._approved_tool_name or not self._approved_before:
            changed = sorted(self._approved_before) or [tool_name]
        else:
            if raw is None:
                raw = self._write_resources.products.get_details(self._product_id)
            changed = changed_fields(
                tool_name,
                live=field_values(tool_name, raw),
                expected=self._approved_before,
                expected_hashes=self._approved_before_hashes,
            )
            if not changed and not any(
                field in self._approved_before for field in field_values(tool_name, raw)
            ):
                changed = sorted(self._approved_before)
        if changed:
            self._before_raw = None
            if self._on_read_back_refused is not None:
                self._on_read_back_refused(
                    tool_name=tool_name, tiktok_product_id=self._product_id, fields=changed
                )
            raise ApprovedBeforeChangedError(operation=tool_name, fields=changed)
        assert raw is not None
        return raw

    def _after_read_dispatch(self, *, tool_name: str) -> None:
        if tool_name == "get_category_candidates" and self._concurrency_guard is not None:
            # P64 (D73.5): the create run's source listing, kept in RunState so the
            # consent step can hold the seller's edit to the source-title rule.
            assert self._read_resources is not None
            self._concurrency_guard.set_product_detail(
                self._read_resources.products.get_details(self._product_id)
            )
            return
        if tool_name != "get_product_information" or self._concurrency_guard is None:
            return
        assert self._read_resources is not None  # a READ dispatch got this far
        # ADR-073 decision 4: "captured when the agent reads the product" —
        # a dedicated re-read, independent of the handler's own sanitized
        # output (see concurrency.py's module docstring for why this module
        # never reuses tools/product.py's sanitize-shaped result for
        # hashing).
        raw = self._read_resources.products.get_details(self._product_id)
        self._concurrency_guard.record_basis(extract_mutable_fields(raw))
        # #1389: keep the RAW detail too, not just the hashes derived from
        # it. The B-4 edit body needs this product's own category_id, skus
        # and package_weight, and the write runs on the RESUME leg where
        # get_product_information never runs again. The guard is the object
        # both the executor and the runner hold, so it is what carries this
        # to `_sync_product_detail` and on into RunState.
        self._concurrency_guard.set_product_detail(raw)

    def _after_refused_write(self) -> None:
        # P64: the before-read of a write TikTok refused is never paired with an after.
        self._before_raw = None

    def _after_dispatch(self, *, tool_name: str, spec: ToolSpec) -> None:
        raw: Mapping[str, Any] | None = None
        before = self._before_raw
        self._before_raw = None
        if before is not None and self._write_value_recorder is not None:
            assert self._write_resources is not None
            # P8-C: the "after" read, and the per-field diff against "before".
            raw = self._write_resources.products.get_details(self._product_id)
            writes = diff_write(
                tool_name,
                before=field_values(tool_name, before),
                after=field_values(tool_name, raw),
                intended=self._intended_values(tool_name),
            )
            read_at = self._before_read_at
            writes = [replace(write, before_read_at=read_at) for write in writes]
            call_id, _params = self._current_call
            if writes and call_id is not None:
                self._write_value_recorder.record(
                    tool_name=tool_name,
                    tool_call_id=call_id,
                    tiktok_product_id=self._product_id,
                    writes=writes,
                )
        if not self._is_scoped_write(tool_name=tool_name, spec=spec):
            return
        assert self._write_resources is not None
        assert self._concurrency_guard is not None
        # Post-write basis refresh (concurrency.py's module docstring):
        # this run's own successful write must not be mistaken for a
        # competing edit on a later same-operation call.
        if raw is None:
            raw = self._write_resources.products.get_details(self._product_id)
        self._concurrency_guard.record_basis(extract_mutable_fields(raw))

    def _build_request_payload(
        self, *, tool_name: str, params: BaseModel
    ) -> ToolExecutionRequestPayload | None:
        """Build the `ToolExecutionRequestPayload` `ToolExecutionLedger`
        persists as `payload_json` (issue #1215 / AGT-W4B) — in the shape
        `workers.impact_reader.classify.classify_mutation_kinds` and
        `workers.impact_reader.pipeline`/`queries.extract_payload` actually
        read (see `ledger.ToolExecutionRequestPayload`'s docstring), not the
        `ToolSpec.input_model` shape verbatim: `UpdateProductPriceInput`
        carries no `price_update` field (it has `skus`), and neither input
        model carries `product_id` at all (ADR-070 decision 1 keeps raw
        vendor IDs out of the LLM-facing schema) — this method is what
        bridges the two, from constructor-bound state
        (`self._product_id`/`self._staged_image_uri`), never from anything
        an agent could spoof through tool call arguments.

        Returns `None` for WRITE tools this reader does not classify (e.g.
        `upload_product_image`), leaving `payload_json` at the `ToolExecution`
        model's own default (`"{}"`) — unchanged from before this slice.
        """
        if isinstance(params, UpdateProductPriceInput):
            return ToolExecutionRequestPayload(
                product_id=self._product_id,
                price_update=[
                    {"sku_ref": sku.sku_ref, "amount": sku.amount, "currency": sku.currency}
                    for sku in params.skus
                ],
            )
        if isinstance(params, UpdateProductListingInput):
            return ToolExecutionRequestPayload(
                product_id=self._product_id,
                title=params.title,
                description=params.description,
                # The raw staged asset URI, never the LLM-facing
                # `attach_staged_image: bool` alone — this is a persisted
                # analytics record, not agent-facing output, so ADR-070
                # decision 2's "the model never sees the URI" constraint
                # (which governs tool *output*) does not apply here.
                image_uri=self._staged_image_uri if params.attach_staged_image else None,
            )
        return None


__all__ = [
    "DomainToolExecutor",
    "ProductToolExecutor",
    "ToolExecutionError",
    "ToolExecutor",
]
