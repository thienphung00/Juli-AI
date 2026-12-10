"""Demo Decisions read API (#1283, AGT-W5A) — authenticated GET list/detail,
scoped to the caller's own shop.

**Posture changed here.** Originally (#718, B-6) these routes were
unauthenticated and resolved a server-bound `DEMO_REFERENCE_SHOP_ID` — same
pattern as `GET /v1/demo/analytics` (#531), via
`api.routes.demo_analytics.get_demo_reference_shop_id`. On the deployed host
that reference shop was a real merchant's production shop, so the routes
served a live seller's recommendations — titles, descriptions, rationales,
expected-impact figures — to any caller who could reach the URL, with no
credentials at all (#1283). Separately, the routes ignored `X-Shop-Id`
entirely while `POST /v1/demo/decisions/{id}/approve`
(`api/routes/demo_execution.py`) already honoured it via `get_active_shop` —
so a card a caller could *see* was not necessarily a card that caller could
*approve*.

Both problems close the same way: `get_current_user` + `get_active_shop`,
exactly the auth `POST /v1/demo/decisions/{id}/approve` already requires
(ADR-075 decision 3). ADR-075 decision 3 deliberately left these two
read-only routes as "P-UI's call" while bringing every route that can
create/watch/steer/confirm a run under auth; this is that call (#1283).
`get_demo_reference_shop_id` / `DEMO_REFERENCE_SHOP_ID` are no longer
involved on this surface — shop scope comes from the authenticated caller's
`X-Shop-Id` header, resolved and ownership-checked by `get_active_shop`, the
same channel every other authenticated `/v1/*` read route uses (e.g.
`api/routes/action_cards.py`, `api/routes/products.py`). There is no more
`shop_id` query param on either route — that guard existed specifically to
stop a caller from redirecting the old server-bound routes off the
reference shop, and its rationale evaporates once shop scope is a real,
ownership-checked per-caller value.

"Emission-gated" means `ActionCard.surfaced_at`-gated (#716, B-4): only the
active set `apply_emission_budget` most recently surfaced for the caller's
shop is returned. A suppressed candidate, or a card belonging to any other
shop, is never distinguishable from a nonexistent id — detail lookup 404s
for all three cases identically (see `services/demo_decisions/read.py`).

This module never computes anything live — it only reads already-persisted
`ActionCard` rows (Postgres, sole source of truth per ADR-038). There is no
Redis dependency and no code path that turns a *query* failure into a
silently-invented empty list; an unhandled exception from the `list`/`get`
query itself surfaces as a 500, same pattern as `api/routes/action_cards.py`
/ `api/routes/demo_execution.py`.

Row-level resilience (#718 Review finding 1): the list endpoint is
per-row resilient to a *persisted row* whose shape the strict response
schema rejects — one malformed `recommendation_payload` is dropped (logged,
never leaked) rather than 500ing the whole public feed, since a partial
result (every other row) is both safe and strictly better than none. The
detail endpoint is deliberately **not** row-resilient the same way: a
single lookup has no partial result to preserve, so a malformed row there
surfaces as a 500 rather than a misleading 404 (see
`get_demo_decision`'s docstring for the full reasoning).
"""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.dependencies import get_active_shop
from juli_backend.api.reviewer import reviewer_context
from juli_backend.database import Shop, get_session
from juli_backend.models.models import ActionCard
from juli_backend.services import shop_rules, tiktok_cards
from juli_backend.services.demo_decisions import (
    CardContext,
    DecisionNotFound,
    get_surfaced_decision,
    list_surfaced_decisions_with_auto_levers,
    load_card_contexts,
    mask_decision_payload,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/demo/decisions", tags=["demo"])


class DemoDecisionExpectedImpact(BaseModel):
    metric: str
    value: float
    confidence: str


class DemoDecisionReasoning(BaseModel):
    copy_source: str | None = None
    why: str | None = None
    expected_impact: str | None = None
    next_steps: list[str] = []
    source_kpi_ids: list[str] = []


class DemoDecisionStage(BaseModel):
    code: str
    label: str


class DemoDecisionLeverEvidence(BaseModel):
    code: str
    source: str
    detail: str | None = None


class DemoDecisionLever(BaseModel):
    code: str
    label: str
    action: str
    detail: str | None = None
    confirmed: bool = False
    evidence: list[DemoDecisionLeverEvidence] = []


class DemoDecisionMainKpi(BaseModel):
    key: str
    label: str
    value: str
    raw: float | None = None


class DemoDecisionTrigger(BaseModel):
    code: str
    gap: float
    sentence: str


class DemoDecisionGap(BaseModel):
    value: float | None = None
    shop_median: float | None = None
    prior: float | None = None
    gap_vs_median: float | None = None
    gap_vs_prior: float | None = None
    median_peers: int = 0
    cleared_floor: bool = False


class DemoDecisionShopMedians(BaseModel):
    ctr: float | None = None
    ctor: float | None = None
    aov: float | None = None
    peers: dict[str, int] = {}


class DemoDecisionBmsm(BaseModel):
    threshold_items: int
    percent: int
    percent_is_estimate: bool
    source: str | None = None
    orders: int | None = None
    window_days: int | None = None


class DemoDecisionRecoverableBasis(BaseModel):
    label: str
    stage_rate: str
    current_rate: float
    reference_rate: float
    reference: str
    volume_per_day: float
    aov: float | None = None
    window_days: int


class DemoDecisionQuickScan(BaseModel):
    """A quick-scan card's label (fast track P17, D26; contract p17-onboarding-speed.md §1)."""

    label: str | None = None
    confidence: str | None = None
    window_days: int | None = None
    scanned_at: str | None = None
    basis: str | None = None


class DemoDecisionDiagnosis(BaseModel):
    """ADR-106 stage diagnosis of one product (Optimize Product cards only)."""

    version: str
    as_of: str
    rank: int
    status: str
    status_label: str
    stage: DemoDecisionStage
    lever: DemoDecisionLever
    main_kpi: DemoDecisionMainKpi
    trigger: DemoDecisionTrigger
    gaps: dict[str, DemoDecisionGap] = {}
    shop_medians: DemoDecisionShopMedians | None = None
    bmsm: DemoDecisionBmsm | None = None
    caveats: list[str] = []
    channel_scope: str | None = None
    recoverable_gmv_per_day: float | None = None
    recoverable_gmv_basis: DemoDecisionRecoverableBasis | None = None
    product_title: str | None = None
    tiktok_product_id: str | None = None
    #: P17: set on a quick-scan card.
    quick_scan: DemoDecisionQuickScan | None = None


class DemoDecisionWindow(BaseModel):
    start: str
    end: str
    days_with_data: int


class DemoDecisionMetric(BaseModel):
    key: str
    label: str
    unit: str
    definition: str | None = None
    current: float | None = None
    previous: float | None = None
    change: float | None = None
    confidence: str | None = None
    note: str | None = None


class DemoDecisionEvidence(BaseModel):
    """The product's funnel, last 30 days vs the 30 before (TikTok's KPI names)."""

    window_days: int
    current: DemoDecisionWindow
    previous: DemoDecisionWindow
    channel_scope: str | None = None
    metrics: list[DemoDecisionMetric] = []
    notes: list[str] = []


class DemoDecisionCardKpi(BaseModel):
    key: str
    label: str
    current: float | None = None
    target: float | None = None
    unit: str


class DemoDecisionCardLever(BaseModel):
    code: str
    label: str
    executor: str


class DemoDecisionCardField(BaseModel):
    field: str
    label: str


class DemoDecisionCardBeforeAfter(BaseModel):
    field: str
    label: str
    before: str
    after: str


class DemoDecisionCardSource(BaseModel):
    """P75: one video / LIVE session behind a content card (what tells two cards apart)."""

    video_id: str | None = None
    live_id: str | None = None
    title: str = ""
    date: str | None = None


class DemoDecisionCardContent(BaseModel):
    """A content card's extra block (contract p14-content-cards.md §1, fast track P14-E)."""

    kind: str
    action_label: str
    chip: str
    will_draft: list[str] = []
    measure: str = ""
    sources: list[DemoDecisionCardSource] = []


class DemoDecisionCard(BaseModel):
    """The recommendation card (contract p10-quyet-dinh.md §1, fast track P10-A)."""

    seller_sku: str | None = None
    seller_sku_more: int = 0
    product_title: str | None = None
    #: P75c: the card's own TikTok product id (the reviewer mask keys the title alias on it).
    tiktok_product_id: str | None = None
    workflow_label: str
    updated_at: str | None = None
    status: str
    main_kpi: DemoDecisionCardKpi
    expected_gmv_per_month: int | None = None
    reason_short: str
    reason_full: str
    tiktok_codes: list[str] = []
    lever: DemoDecisionCardLever
    change_fields: list[DemoDecisionCardField] = []
    before_after: list[DemoDecisionCardBeforeAfter] = []
    gmv_method: str | None = None
    #: P14-B (D24.6): the rank was weighted by the shop's history for the action.
    adjusted_by_history: bool = False
    content: DemoDecisionCardContent | None = None
    #: P17 (D26): a quick-scan card ("Đề xuất nhanh · dựa trên 14 ngày", "Tham khảo").
    quick_scan: DemoDecisionQuickScan | None = None
    #: P23 (D29): mirrored from the recommendation for the card UI.
    target_metric: str | None = None
    confidence: str | None = None
    kpi: DemoDecisionKpi | None = None
    gmv_estimate: DemoDecisionGmvEstimate | None = None
    sibling_cards: int | None = None
    forecast: DemoDecisionForecast | None = None
    #: P30 (D34.8): one plain sentence about the card's group, once measured.
    group_result: str | None = None


class DemoDecisionKpi(BaseModel):
    """D29.7 / 29.10: the card's KPI in the target metric's unit (P23 contract)."""

    metric: str
    current: float
    target: float
    target_min: float
    target_max: float
    display: str
    band_pct: float
    window_days: int
    low_data: bool = False
    day14_only: bool = False
    #: D32: the channel the KPI is read and measured on -- "product_card" /
    #: "video" / "live", or "total" (all channels; also every pre-D32 card).
    channel: str = "total"


class DemoDecisionGmvEstimate(BaseModel):
    per_month_min: float
    per_month_max: float


class DemoDecisionForecastStale(BaseModel):
    data_through: str


class DemoDecisionForecast(BaseModel):
    """Forecast grill F2/F5/F6/F8/F9: one P50 scenario per month; null = "—"."""

    data_through: str
    #: F2: set when the data is older than TikTok's expected lag (no numbers then).
    stale: DemoDecisionForecastStale | None = None
    #: F6: "own" | "shop" | "pooled" | "prior".
    source: str
    scenario: str = "gmv_p50"
    target_metric: str
    target_lift: float | None = None
    orders_per_month: float | None = None
    gmv_per_month: float | None = None
    #: F9: null until the TikTok profit adapter exists.
    profit_per_month: float | None = None


class DemoDecisionRecommendation(BaseModel):
    workflow_name: str | None = None
    priority: int | None = None
    rationale: str | None = None
    expected_impact: DemoDecisionExpectedImpact | None = None
    preconditions_met: bool | None = None
    user_action_required: bool | None = None
    source_kpi_ids: list[str] = []
    reasoning: DemoDecisionReasoning | None = None
    diagnosis: DemoDecisionDiagnosis | None = None
    evidence: DemoDecisionEvidence | None = None
    card: DemoDecisionCard | None = None
    #: P23 (D29): "ctr" | "ctor" | "aov" | "impressions".
    target_metric: str | None = None
    #: P23 (D29.6): "high" | "medium" | "low".
    confidence: str | None = None
    kpi: DemoDecisionKpi | None = None
    gmv_estimate: DemoDecisionGmvEstimate | None = None
    #: P23 (D29.4): other active cards of the same product and target metric.
    sibling_cards: int | None = None
    #: Forecast grill: the card's P50 numbers (additive).
    forecast: DemoDecisionForecast | None = None


class DemoDecisionItem(BaseModel):
    id: uuid.UUID
    title: str
    description: str
    severity: str
    priority: int
    computed_at: str | None = None
    surfaced_at: str | None = None
    is_executable: bool
    recommendation: DemoDecisionRecommendation


class DemoDecisionListResponse(BaseModel):
    success: bool = True
    data: list[DemoDecisionItem]
    error: str | None = None


class DemoDecisionDetailResponse(BaseModel):
    success: bool = True
    data: DemoDecisionItem | None = None
    error: str | None = None


def _build_masked_item(
    card: ActionCard,
    shop_id: uuid.UUID,
    allowed_levers: frozenset[str] | None = None,
    card_context: CardContext | None = None,
) -> DemoDecisionItem | None:
    """Validate one card's masked envelope against the strict typed response
    schema; return ``None`` (never raise) if the persisted payload doesn't
    match the expected shape.

    ``mask_decision_payload`` is an allowlist *copy*, not a type check — it
    happily forwards a key with the wrong shape (e.g. ``source_kpi_ids`` as
    a list of dicts instead of ``list[str]``). ``DemoDecisionItem``'s
    pydantic schema is what actually rejects that shape, which is the
    correct security outcome (nothing malformed is ever serialized into the
    public response). This function is what turns that rejection into a
    per-row drop instead of a whole-response 500 (#718 Review finding 1).

    Observable via a structured log carrying only ``shop_id`` (the
    authenticated caller's own shop, server-resolved from ``X-Shop-Id`` —
    never a raw request value) and the card's own opaque ``id`` plus a
    structural validation reason (field path + pydantic error type/message)
    — never the raw ``recommendation_payload``, never ``title``/
    ``description`` (may carry seller content), and never ``workflow_key``,
    matching the no-PII/no-raw-payload/no-workflow_key discipline
    ``services/action_cards/emission_budget.py``'s suppression logging
    follows.
    """
    try:
        return DemoDecisionItem(
            **mask_decision_payload(card, allowed_levers=allowed_levers, card_context=card_context)
        )
    except ValidationError as exc:
        logger.warning(
            "demo_decisions_row_dropped_invalid_shape",
            extra={
                "shop_id": str(shop_id),
                "action_card_id": str(card.id),
                "validation_errors": exc.errors(
                    include_url=False, include_context=False, include_input=False
                ),
            },
        )
        return None


def _sandbox_reviewer(request: Request) -> bool:
    """P64 (D73.3): a partner reviewer on Juli's writable sandbox pin (no seller, no other pin)."""
    context = reviewer_context(request)
    pin = context.pin if context is not None else None
    return pin is not None and pin.sandbox and pin.writes_enabled


@router.get("", response_model=DemoDecisionListResponse)
async def list_demo_decisions(
    request: Request,
    session: AsyncSession = Depends(get_session),
    shop: Shop = Depends(get_active_shop),
) -> DemoDecisionListResponse:
    """Ranked, emission-gated active Decision set for the authenticated
    caller's own shop (resolved from ``X-Shop-Id`` via ``get_active_shop``,
    #1283).

    Per-row resilient (#718 Review finding 1): a single persisted row whose
    ``recommendation_payload`` doesn't match the strict response schema is
    dropped — logged, never serialized, never leaked — rather than failing
    the entire feed. One malformed row must not blank out every other
    legitimately surfaced Decision for this caller's shop.
    """
    shop_id = shop.id
    sandbox_reviewer = _sandbox_reviewer(request)

    try:
        # P69: the cards and the shop's auto_levers rule in one statement.
        cards, allowed_levers = await list_surfaced_decisions_with_auto_levers(
            session, shop_id, include_reviewer_cards=sandbox_reviewer
        )
        if sandbox_reviewer:
            from juli_backend.services import reviewer as reviewer_service

            # P69: when both reviewer cards are already surfaced (and the promotion
            # card's TikTok check is fresh), the ensures below would change nothing;
            # skip them and their reads. Otherwise ensure, then read the set again.
            if not reviewer_service.reviewer_cards_current(shop_id, cards):
                # P64 (D73.3): the sandbox reviewer's one "Tạo sản phẩm" card (a real row).
                await reviewer_service.ensure_create_product_card(session, shop_id)
                # P65 (D74): and its one "Tạo khuyến mãi" card.
                await reviewer_service.ensure_create_promotion_card(session, shop_id)
                cards, allowed_levers = await list_surfaced_decisions_with_auto_levers(
                    session, shop_id, include_reviewer_cards=True
                )
    except Exception:
        logger.exception(
            "demo_decisions_list_failed",
            extra={"shop_id": str(shop_id)},
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to read demo decisions",
        ) from None

    contexts = await load_card_contexts(session, shop_id, cards)
    items = [
        item
        for card in cards
        if (item := _build_masked_item(card, shop_id, allowed_levers, contexts.get(card.id)))
        is not None
    ]
    if sandbox_reviewer:
        await session.commit()  # the ensured card
    logger.info(
        "demo_decisions_list_read",
        extra={"shop_id": str(shop_id), "count": len(items)},
    )
    return DemoDecisionListResponse(data=items)


class CardLifecycleItem(BaseModel):
    """Batch 9 (D418): one TikTok card's plan and lifecycle state, as the jobs stored them."""

    action_card_id: uuid.UUID
    run_ids: list[uuid.UUID]
    planned_start: str | None = None
    planned_end: str | None = None
    write_method: str | None = None
    #: D420 F7: ``None`` for a legacy card the jobs have not reached (the Shopee NO_STATE shape)
    state: str | None = None
    state_label: str | None = None
    state_since: str | None = None
    closed_at: str | None = None
    closed_reason: str | None = None
    can_replan: bool = False
    #: Q114 / D420 F1: seller changes on TikTok to a field the card would change, before its
    #: start (``field``, ``value``, ``at`` ISO time, ``planned`` = Juli's value)
    outside_changes: list[dict[str, str | None]] = Field(default_factory=list)


class CardLifecycleResponse(BaseModel):
    success: bool = True
    data: list[CardLifecycleItem]


@router.get("/lifecycle", response_model=CardLifecycleResponse)
async def list_card_lifecycle(
    session: AsyncSession = Depends(get_session),
    shop: Shop = Depends(get_active_shop),
) -> CardLifecycleResponse:
    """Every approved TikTok card of the caller's shop with its stored lifecycle fields (closed
    cards included: Đo lường lists them with Tối ưu). Reads only (D419 L12): the 15-minute job
    and the handlers compute and store the fields."""
    stored = await tiktok_cards.stored_fields(session, shop.id)
    runs = await tiktok_cards.run_ids_by_card(session, shop.id, list(stored))
    return CardLifecycleResponse(
        data=[
            CardLifecycleItem(action_card_id=card_id, run_ids=runs.get(card_id, []), **fields)
            for card_id, fields in stored.items()
        ]
    )


@router.get("/{action_card_id}", response_model=DemoDecisionDetailResponse)
async def get_demo_decision(
    action_card_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
    shop: Shop = Depends(get_active_shop),
) -> DemoDecisionDetailResponse:
    """Single emission-gated Decision for the authenticated caller's own
    shop (resolved from ``X-Shop-Id`` via ``get_active_shop``, #1283). 404
    (safe default) for a suppressed candidate, a nonexistent id, or a card
    belonging to another shop — tenant existence is never leaked through
    this endpoint.

    Deliberately *not* row-resilient like the list endpoint (#718 Review
    finding 1): a detail lookup has no partial result to preserve, so if the
    one row the caller asked for fails the strict response schema, there is
    nothing safe to "serve the rest of". Degrading that to a 404 would
    misrepresent a genuine data-integrity problem as "this Decision doesn't
    exist" — a strictly worse signal for on-call debugging than an honest,
    logged 500 (the caller already has this id from a prior list response,
    so 404 here would look like a resource that vanished, not one that's
    malformed). A malformed row is therefore surfaced through the same
    ``except Exception`` -> 500 contract as any other unexpected read
    failure on this route, not silently downgraded to 404.
    """
    shop_id = shop.id

    try:
        card = await get_surfaced_decision(
            session,
            shop_id,
            action_card_id,
            include_reviewer_cards=_sandbox_reviewer(request),
        )
        allowed_levers = await shop_rules.auto_levers(session, shop_id)
        contexts = await load_card_contexts(session, shop_id, [card])
        item = DemoDecisionItem(
            **mask_decision_payload(
                card, allowed_levers=allowed_levers, card_context=contexts.get(card.id)
            )
        )
    except DecisionNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Decision not found",
        ) from exc
    except Exception:
        logger.exception(
            "demo_decisions_detail_failed",
            extra={
                "shop_id": str(shop_id),
                "action_card_id": str(action_card_id),
            },
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to read demo decision",
        ) from None

    return DemoDecisionDetailResponse(data=item)
