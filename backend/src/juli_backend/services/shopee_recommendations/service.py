"""Recommendation use cases: generate + rank + persist, read, what-if, decide, execute.

Every function runs under the shop's tenant scope on the caller's session and never commits
(the route commits after its audit row). The approval cycle is ADR-118's (`shop_proposals`);
this module adds the card contents (frozen at `proposed`), the ranking and the journey events.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.card_events import (
    ACTOR_JULI,
    ACTOR_SELLER,
    ACTOR_SYSTEM,
    DISMISS_REASON_CODES,
    EVENT_ACCEPTED,
    EVENT_DISMISSED,
    EVENT_EDITED,
    EVENT_EXECUTED,
    EVENT_EXPIRED,
    EVENT_IMPACT_FINAL,
    EVENT_IMPACT_PRELIMINARY,
    EVENT_MISMATCH,
    EVENT_NOT_SEEN,
    EVENT_REVERTED,
    EVENT_VERIFIED,
    EVENT_WHATIF_ADJUSTED,
    CardEvent,
)
from juli_backend.models.shop_proposals import (
    STATUS_APPROVED,
    STATUS_CHANGES_REQUESTED,
    STATUS_DRAFT,
    STATUS_EXECUTED,
    STATUS_PLANNED,
    STATUS_REJECTED,
    STATUS_SENT,
    STATUS_WITHDRAWN,
    ShopProposal,
)
from juli_backend.models.shopee_fill import ShopeeFillJob
from juli_backend.models.shopee_plans import PLAN_DRAFT, ShopRecoPlan, ShopRecoPlanCard
from juli_backend.services.card_events import keys, verification
from juli_backend.services.forecast import triggers as trg
from juli_backend.services.shop_proposals import cycle as proposals
from juli_backend.services.shop_proposals import lifecycle, lifecycle_sweep
from juli_backend.services.shop_proposals.cycle import ProposalError
from juli_backend.services.shopee_analytics import loaders
from juli_backend.services.shopee_analytics.critical import build_critical
from juli_backend.services.shopee_recommendations import (
    card_source,
    change_sets,
    codes,
    combo,
    config,
    fill_queue,
    fill_refs,
    freshness,
    job_view,
    manual,
    measurement_view,
    plan_codes,
    product_queue,
    result_store,
    revert_fill,
    running,
    store,
    trigger_adapter,
    versions,
)
from juli_backend.services.shopee_recommendations import (
    sheet as sheet_mod,
)
from juli_backend.services.shopee_recommendations import targets as multi
from juli_backend.services.shopee_recommendations.cards import build_card
from juli_backend.services.shopee_recommendations.env import RecoEnv
from juli_backend.services.shopee_recommendations.generators import generate
from juli_backend.services.shopee_recommendations.kinds import KINDS, kind_label, spec
from juli_backend.services.shopee_recommendations.learning import executed_change_days
from juli_backend.services.shopee_recommendations.loader import load_env
from juli_backend.services.shopee_recommendations.mega import (
    MegaWindow,
    build_mega_card,
    candidate_of_card,
    children_from_card,
    fit_children,
    select_children,
    window_from_card,
)
from juli_backend.services.shopee_recommendations.model import Candidate
from juli_backend.services.shopee_recommendations.ranking import (
    Gaps,
    RankInput,
    RankResult,
    month_days_of,
    month_gaps,
    rank,
)

logger = logging.getLogger(__name__)

ERROR_NO_DATA = "reco_no_data"
ERROR_UNKNOWN_CARD = "reco_card_not_found"
ERROR_BAD_INPUT = "reco_invalid"
ERROR_DUPLICATE_OPEN = "reco_duplicate_open"
SELLER_HIDDEN = (STATUS_DRAFT, STATUS_WITHDRAWN, "superseded")
OPEN_STATUSES = product_queue.OPEN_STATUSES


def _naive(now: datetime) -> datetime:
    return now.replace(tzinfo=None) if now.tzinfo else now


def short_id(value: str | uuid.UUID) -> str:
    """A stable short hash for printing a product id without naming it."""
    return hashlib.sha256(str(value).encode()).hexdigest()[:8]


# ----------------------------------------------------------------------------- inputs


def _rank_input(card_id: str, card: dict[str, Any], env: RecoEnv) -> RankInput:
    ri = card["rank_inputs"]
    acc = env.acceptance.rate(card["change_kind"]) if env.acceptance else None
    return RankInput(
        id=card_id,
        kind=card["change_kind"],
        family=card["family"],
        items=tuple(card["scope"]["product_ids"]),
        floor_breach=ri["floor_breach"],
        dprofit_p50=ri["dprofit_p50"],
        spend_after=ri["spend_after"],
        spend_cap=ri["spend_cap"],
        in_stock=ri["in_stock"],
        kpi_p25=ri["kpi_p25"],
        dgmv_p25=ri["dgmv_p25"],
        acceptance=acc,
        kg_value=ri.get("kg_value"),
        trigger_type=card.get("trigger_type") or trg.OPPORTUNITY,
        dgmv_p50=ri.get("dgmv_p50"),
        urgency=float(ri.get("urgency") or 0.0),
    )


def gaps_of(env: RecoEnv) -> Gaps:
    view = env.view
    t = env.rules
    margin = view.profit.margin_pct
    targets: dict[str, float | None] = {}
    for k in ("gmv_month", "orders_month", "aov_month", "margin_pct"):
        value = t.target(k)
        targets[k] = None if value is None else float(value)
    return month_gaps(
        targets=targets,
        gmv_30d=float(env.shop_gmv_30d),
        orders_30d=float(env.shop_orders_30d),
        margin_pct=None if margin is None else float(margin),
        window_days=env.window_days,
        month_days=month_days_of(env.as_of.year, env.as_of.month),
    )


def apply_acceptance_defaults(env: RecoEnv, cand: Candidate) -> None:
    """Move numeric slider defaults toward what approved cards ended with (>= 3 adjustments);
    reverted when the moved inputs break a floor. Never touches an effect estimate."""
    if env.acceptance is None:
        return
    from juli_backend.services.shopee_recommendations.evaluate import evaluate

    moved: dict[str, float] = {}
    original = dict(cand.inputs)
    for sl in spec(cand.kind).sliders:
        base = cand.inputs.get(sl.key)
        if not isinstance(base, int | float) or isinstance(base, bool):
            continue
        new = env.acceptance.default_for(cand.kind, sl.key, float(base), sl.minimum, sl.maximum)
        if new != base:
            step = sl.step or 1
            new = round(new / step) * step
            cand.inputs[sl.key] = int(new) if float(new).is_integer() else new
            moved[sl.key] = new
    if moved:
        ev = evaluate(env, cand)
        if ev.refusal or ev.breaches:
            cand.inputs.clear()
            cand.inputs.update(original)
        else:
            cand.extra["default_source"] = dict.fromkeys(moved, "acceptance")


# --------------------------------------------------------------------------- generate


@dataclass
class GenerationReport:
    as_of: date
    generated: int = 0
    persisted: int = 0
    by_family: Counter[str] = field(default_factory=Counter)
    by_kind: Counter[str] = field(default_factory=Counter)
    rank: RankResult | None = None
    mega: dict[str, Any] | None = None
    top: list[dict[str, Any]] = field(default_factory=list)
    card_ids: list[str] = field(default_factory=list)
    skipped_refusals: Counter[str] = field(default_factory=Counter)
    skipped_duplicates: int = 0
    #: the same change on a product whose card expired within 7 days (owner #276)
    skipped_cooldown: int = 0
    #: ranked cards beyond ``max_cards``
    over_limit: int = 0

    def skip_counts(self) -> dict[str, int]:
        """Why candidates made no new card, one count per reason, zeros left out: ``refused`` (the
        card builder), ``below_band``, a ranking filter (the first one failed, e.g.
        ``locked_by_plan``), ``duplicate_open``, ``expired_recently`` and ``over_daily_limit``."""
        out: Counter[str] = Counter()
        for key, n in self.skipped_refusals.items():
            out["below_band" if key.startswith("below_band:") else "refused"] += n
        if self.rank is not None:
            out.update(self.rank.counts)
        out["duplicate_open"] += self.skipped_duplicates
        out["expired_recently"] += self.skipped_cooldown
        out["over_daily_limit"] += self.over_limit
        return {key: n for key, n in sorted(out.items()) if n}

    def json(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "generated": self.generated,
            "persisted": self.persisted,
            "by_family": dict(self.by_family),
            "by_kind": dict(self.by_kind),
            "ranking": None if self.rank is None else self.rank.json(),
            "top": self.top,
            "mega": self.mega,
            "refusals": dict(self.skipped_refusals),
            "duplicates": self.skipped_duplicates,
            "expired_recently": self.skipped_cooldown,
        }


async def executed_days(
    session: AsyncSession, shop_id: uuid.UUID, first: date, last: date
) -> frozenset[date]:
    """Days a verified change was running (from its verified time for the card's plan, 14 days
    when it has none): the flow baseline leaves them out so it does not learn them as normal."""
    rows = (
        await session.execute(
            select(CardEvent.card_id, CardEvent.occurred_at).where(
                CardEvent.shop_id == shop_id,
                CardEvent.event_type == "verified",
                CardEvent.card_id.is_not(None),
            )
        )
    ).all()
    changes: list[tuple[datetime, int]] = []
    plan_days: dict[uuid.UUID, int] = {}
    for r in rows:
        if r.card_id not in plan_days:
            meta = await store.card_meta(session, shop_id, r.card_id)
            plan_days[r.card_id] = int(meta.get("plan_days") or 14)
        changes.append((_naive(r.occurred_at), plan_days[r.card_id]))
    return executed_change_days(changes, first, last)


async def old_bottleneck_pass(session: AsyncSession, shop_id: uuid.UUID) -> bool:
    """Does the old bottleneck pass run for this shop (D690 (B), D853)? Off only when card sync
    runs on Shopee (``BOTTLENECK_CARD_SYNC_PLATFORMS``) AND the owner switched the shop on
    (``shop_rules.bottleneck_engine_on``). A failed read is off: the old pass runs (logged,
    type only). Caller holds the shop's scope."""
    from juli_backend.core.config import card_sync_on
    from juli_backend.services.shop_rules import rules as shop_rules

    if not card_sync_on("shopee"):
        return True
    try:
        async with session.begin_nested():
            on = await shop_rules.bottleneck_engine_on(session, shop_id)
    except Exception as exc:  # type only: a message can carry client values
        logger.error(
            "bottleneck_switch_read_failed",
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
        )
        return True
    return not on


async def build_candidates(
    session: AsyncSession, shop_id: uuid.UUID, env: RecoEnv, *, bottleneck: bool | None = None
) -> tuple[list[Candidate], dict[str, Any]]:
    """The shop's candidates; ``bottleneck=False`` leaves out the bottleneck path (D690:
    ``generators.generate``). ``None`` (Chat, Ops generate, the sample seed, a by-hand daily
    run): :func:`old_bottleneck_pass` decides from the owner's switch (verify F4); the chain
    passes its own once-per-run answer."""
    if bottleneck is None:
        bottleneck = await old_bottleneck_pass(session, shop_id)
    window = env.view.window
    series = await loaders.load_flow_series(session, shop_id, window.end)
    skip = await executed_days(session, shop_id, window.end - timedelta(days=399), window.end)
    if skip:
        series = {k: {d: v for d, v in s.items() if d not in skip} for k, s in series.items()}
    critical = trigger_adapter.augment_critical(env, build_critical(env.ctx, env.view, series))
    cands = generate(env, critical, bottleneck=bottleneck)
    for c in cands:
        apply_acceptance_defaults(env, c)
    return cands, critical


def build_one(env: RecoEnv, cand: Candidate, *, now: datetime) -> dict[str, Any] | None:
    """The card of one candidate, as the daily job builds it: ``build_card`` (title by the kind's
    own rule, the certain layer, the spec) and its versions (several options of one change are
    ONE card with versions). None = the card builder refused it. Chat's cards come through here
    too (``analytics_agent.cards_service``), so a Chat card and a daily card of the same
    candidate are the same card."""
    card = build_card(env, cand, now=now)
    if card is None:
        return None
    card["versions"] = versions.build_versions(env, cand, card, now=now)
    return card


async def store_results(
    session: AsyncSession,
    shop_id: uuid.UUID,
    env: RecoEnv,
    cards: Sequence[dict[str, Any]],
    *,
    now: datetime,
) -> None:
    """One card, one number: each version's engine result (``integrate.evaluate`` through
    ``result_store.compute_many``) is written into the card, and the card is ranked on it. The
    same call for the daily job and for Chat."""
    jobs = [result_store.Job(card) for card in cards]
    if not jobs:
        return
    for job, blocks in zip(
        jobs, await result_store.compute_many(session, shop_id, env, jobs, now=now), strict=True
    ):
        result_store.write_into(job.card, blocks)
        result_store.rank_from_results(job.card)


async def generate_cards(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    now: datetime,
    as_of: date | None = None,
    cycle: str | None = None,
    top_n: int = config.DEFAULT_TOP_N,
    explore_slot: bool = False,
    mega_window: MegaWindow | None = None,
    mega_budget_cap: Decimal | None = None,
    persist: bool = True,
    max_cards: int | None = None,
    staff_id: uuid.UUID | None = None,
    env: RecoEnv | None = None,
    bottleneck: bool | None = None,
) -> GenerationReport:
    """Generate, rank and (optionally) persist the shop's cards as ``draft`` proposals.
    ``bottleneck=False``: without the bottleneck path (D690, ``generators.generate``); ``None``:
    the owner's switch decides (:func:`old_bottleneck_pass`)."""
    now = _naive(now)
    env = env or await load_env(session, shop_id, as_of=as_of, now=now)
    if env is None:
        raise ProposalError(ERROR_NO_DATA, 409, "Shop chưa có số liệu Shopee.")
    cands, _critical = await build_candidates(session, shop_id, env, bottleneck=bottleneck)
    report = GenerationReport(as_of=env.as_of)
    built: list[tuple[Candidate, dict[str, Any]]] = []
    for c in cands:
        card = build_one(env, c, now=now)
        if card is None:
            report.skipped_refusals[c.kind] += 1
            continue
        built.append((c, card))
    # one card, one number: each version's engine result is stored, routed on (F11: the F3 band
    # reads the result's P50) and ranked on
    await store_results(session, shop_id, env, [card for _, card in built], now=now)
    built, below_band = trigger_adapter.route_cards(env, built)  # F11
    report.skipped_refusals.update({f"below_band:{k}": n for k, n in below_band.items()})
    # owner #276: the same change on a product whose card expired within 7 days is not sent again;
    # dropped before ranking, so the product's next change and the next candidate move up
    cooling = await store.cooling_down(session, shop_id, now)
    kept_built = [(c, card) for c, card in built if store.cooldown_key(card) not in cooling]
    report.skipped_cooldown = len(built) - len(kept_built)
    built = kept_built
    report.generated = len(built)
    cards_by_id = {f"c{i}": (c, card) for i, (c, card) in enumerate(built)}
    gaps = gaps_of(env)
    inputs = [_rank_input(cid, card, env) for cid, (_, card) in cards_by_id.items()]
    result = rank(inputs, gaps, locked=env.locked, top_n=top_n, explore_slot=explore_slot)
    kept = [r.id for r in result.ordered]
    mega_card: dict[str, Any] | None = None
    consumed: set[str] = set()
    if mega_window is not None:
        pool = [cards_by_id[i][1] for i in kept]
        chosen = select_children(pool)
        ids = [i for i in kept if cards_by_id[i][1] in chosen]
        children = [cards_by_id[i][0] for i in ids]
        cap = mega_budget_cap if mega_budget_cap is not None else env.daily_cap
        children, removed = fit_children(env, children, mega_window, cap)
        ids = [i for i in ids if any(cards_by_id[i][0] is c for c in children)]
        mega_card = build_mega_card(
            env,
            children,
            mega_window,
            now=now,
            budget_cap_per_day=cap,
            child_ids=[f"child-{n + 1}" for n in range(len(children))],
        )
        if mega_card is not None:
            consumed = set(ids)
            mega_card[result_store.KEY] = result_store.no_spec_block(mega_card, env, now)
            mega_input = _rank_input("mega", mega_card, env)
            mega_input.mega_children_items = tuple(mega_card["locked_items"])
            rest = [i for i in inputs if i.id not in consumed]
            result = rank(
                [*rest, mega_input], gaps, locked=env.locked, top_n=top_n, explore_slot=explore_slot
            )
            mega_card["versions"] = [versions.version_of(mega_card, 1, versions.DEFAULT_LABEL)]
            cards_by_id["mega"] = (children[0], mega_card)
            report.mega = {
                "children": len(ids),
                "kinds": [c.kind for c in children],
                "window": mega_window.json(),
                "consumed_cards": len(consumed),
                "dropped_to_fit": removed,
            }
    report.rank = result
    ranked = {r.id: r for r in result.ordered}
    if report.mega is not None:
        report.mega["ranked"] = "mega" in ranked
        mega_drop = next((d for d in result.dropped if d["id"] == "mega"), None)
        report.mega["dropped_by"] = None if mega_drop is None else mega_drop["reasons"]
    cycle_name = cycle or f"{env.as_of:%Y-%m}"
    kept_all = result.ordered if max_cards is None else result.ordered[:max_cards]
    report.over_limit = len(result.ordered) - len(kept_all)
    if persist:
        await codes.backfill_codes(session, shop_id, now)  # cards that predate migration 116
    queued: set[str] = set()
    for r in kept_all:
        _, card = cards_by_id[r.id]
        card["rank"] = {
            "position": r.position,
            "score": r.score,
            "detail": r.detail,
            "mode": result.mode,
            "explore": r.explore,
        }
        card["product_queue"] = r.product_queue
        report.by_family[card["family"]] += 1
        report.by_kind[card["change_kind"]] += 1
        if persist and await store.find_open_duplicate(session, shop_id, card) is not None:
            report.skipped_duplicates += 1  # S4: the same change is already open
            continue
        if persist:
            cid = await store.save_card(
                session,
                shop_id,
                card,
                cycle=cycle_name,
                position=r.position,
                now=now,
                staff_id=staff_id,
                product_queue=r.product_queue,
            )
            report.card_ids.append(str(cid))
            report.persisted += 1
            queued.update(str(i) for i in card["scope"]["product_ids"][:1])
    if persist and queued:  # merge with the open cards earlier runs left on these products
        await product_queue.requeue_products(session, shop_id, queued, now)
    for r in result.ordered[:5]:
        _, card = cards_by_id[r.id]
        report.top.append(
            {
                "position": r.position,
                "ref": short_id(card["scope"]["product_ids"][0])
                if card["scope"]["product_ids"]
                else short_id(r.id),
                "family": card["family"],
                "kind": card["change_kind"],
                "score": round(r.score, 6),
                "mode": result.mode,
                "dgmv_p25": round(card["rank_inputs"]["dgmv_p25"]),
                "plan": card["measurement_plan"]["label"],
            }
        )
    return report


# ------------------------------------------------------------------------------- read


def _version_brief(v: Mapping[str, Any]) -> dict[str, Any]:
    block = v.get(result_store.KEY)
    return {
        "version": v["version"],
        "code": v.get("code"),
        "label": v.get("label"),
        "status": v.get("status"),
        "ranked": bool(v.get("ranked")),
        "inputs": v.get("inputs"),
        "floor_ok": (v.get("floor") or {}).get("ok"),
        # one card, one number: the version's stored result over its own days (the deprecated
        # ``_month_`` names carry the same figure)
        "dprofit_p50": result_store.p50(block, "profit"),
        "dgmv_p50": result_store.p50(block, "gmv"),
        "days": ((block or {}).get("own") or {}).get("days"),
        "dprofit_month_p50": result_store.p50(block, "profit"),
        "dgmv_month_p50": result_store.p50(block, "gmv"),
        "estimable": bool((block or {}).get("estimable")),
    }


LEGACY_COMBO = {
    "code": "combo_basket",
    "label": "Combo kiểu cũ (giỏ cố định)",
    "note": "Combo lưu trước khi Juli theo form Combo Khuyến Mãi của Shopee (danh sách sản phẩm, "
    "các mức Mua N). Vẫn đọc được; phương án mới dùng form Shopee.",
}


def legacy_of(card: Mapping[str, Any]) -> dict[str, str] | None:
    """P97 D85.15: a combo saved as a fixed basket (items x quantity, optional inline voucher and
    gift) is kept readable and marked; new combos are Shopee's tiers."""
    return dict(LEGACY_COMBO) if card.get("change_kind") == combo.KIND else None


def target_rows(card: Mapping[str, Any]) -> list[dict[str, Any]]:
    """P97 D85.13: a many-target card's rows without the per-target variants."""
    keys = (
        "id",
        "kind",
        "name",
        "ok",
        "refusal",
        "dgmv_p50",
        "dprofit_p50",
        "cost_month",
        "floor_ok",
    )
    return [{k: t.get(k) for k in keys} for t in card.get(multi.KEY) or []]


def _ends_on(cs: Any) -> date:
    if cs.cut_at is not None:
        return lifecycle.vn_day(cs.cut_at)
    return lifecycle.vn_day(cs.started_at) + timedelta(days=int(cs.window_days or 0))


async def measurement_states(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID]
) -> dict[str, dict[str, Any]]:
    """Per executed card: its change set and whether the measurement window has closed (the set is
    done or was cut) -- the card then reads as ``measured`` (``status``; ``execution_status`` keeps
    the proposal's own ``executed``)."""
    from juli_backend.services.shopee_recommendations import running

    wanted = {str(c) for c in card_ids}
    out: dict[str, dict[str, Any]] = {}
    if not wanted:
        return out
    for cs in await change_sets.sets_for(session, shop_id):
        for cid in cs.card_ids or []:
            if str(cid) in wanted:
                out[str(cid)] = {
                    "change_set": str(cs.id),
                    "state": (cs.result or {}).get("state") or cs.status,
                    "label": (cs.result or {}).get("label"),
                    "window_days": cs.window_days,
                    "window_closed": cs.status in (change_sets.SET_DONE, change_sets.SET_CUT),
                    # D175 / D221: the measurement's last VN day (a cut set: the cut day)
                    "ends_on": _ends_on(cs).isoformat(),
                    "actual": (cs.result or {}).get("actual"),
                    "group": (cs.result or {}).get("group"),
                    "measured_with": [
                        m["code"]
                        for m in ((cs.result or {}).get("group") or {}).get("members", [])
                        if m.get("code") and m.get("card_id") != str(cid)
                    ],
                    "clean": (cs.result or {}).get("clean"),
                    "ads_actual": _own_ads_actual(cs.result, str(cid)),
                    # D423: a closed set read in full keeps its figures and verdict
                    "frozen": running.is_frozen(cs),
                }
    return out


async def shown_measurements(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID]
) -> dict[str, dict[str, Any]]:
    """:func:`measurement_states` as the seller may see it (:mod:`.measurement_view`): no set
    figure, label or closed window on a card with no confirmed start, a reverted card, or from
    another card's start (b1201d-fix1 D2)."""
    got = await measurement_view.views(
        session, shop_id, card_ids, await measurement_states(session, shop_id, card_ids)
    )
    return {str(c): v.meta for c, v in got.items() if v.meta is not None}


def _own_ads_actual(result: dict[str, Any] | None, card_id: str) -> dict[str, Any] | None:
    """B4: the card's own entry of the set's ``ads_actual`` (``running.build_ads_actual``, one per
    applied ads card), ``None`` for any other card or a set without one."""
    for entry in (result or {}).get("ads_actual") or []:
        if isinstance(entry, dict) and str(entry.get("card_id")) == card_id:
            return entry
    return None


def _is_expired(p: ShopProposal, meta: Mapping[str, Any] | None) -> bool:
    if p.status != STATUS_WITHDRAWN:
        return False
    return ((meta or {}).get("withdrawn") or {}).get("reason_code") == store.EXPIRED_REASON


def _hidden_from_seller(p: ShopProposal, expired: bool) -> bool:
    """A draft, a superseded card or one Ops took off; an expired card stays, as history."""
    return p.status in SELLER_HIDDEN and not expired


def _summary(
    p: ShopProposal,
    card: dict[str, Any],
    meta: dict[str, Any] | None = None,
    measuring: Mapping[str, Any] | None = None,
    plan_codes_: Mapping[uuid.UUID, str | None] | None = None,
    measurement: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    chosen_n = int((meta or {}).get("chosen_version") or 1)
    block = result_store.version_result(card, chosen_n) or result_store.version_result(card, 1)
    product = p.item_id
    stale_why = freshness.card_stale_reason(card)
    return {
        "id": str(p.id),
        "code": p.code,
        "external_ref": card.get("external_ref"),
        "product_id": product,
        "product_queue": p.product_queue,
        "origin": card.get("origin") or store.ORIGIN_ENGINE,
        "created_by": card.get("created_by"),
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "chosen_version": (meta or {}).get("chosen_version"),
        "acknowledged_breaches": (meta or {}).get("acknowledged_breaches"),
        "groups": (meta or {}).get("groups"),
        "measurement": measurement,
        "plan_id": None if p.lever_plan_id is None else str(p.lever_plan_id),
        "plan_code": (plan_codes_ or {}).get(p.lever_plan_id) if p.lever_plan_id else None,
        "product_measuring": (
            measuring.get(product) if measuring and product and p.status in OPEN_STATUSES else None
        ),
        "versions": [_version_brief(v) for v in versions.versions_of(card)],
        "status": "expired"
        if _is_expired(p, meta)
        else "measured"
        if (measurement or {}).get("window_closed")
        else p.status,
        "execution_status": p.status,
        "cycle": p.cycle,
        "family": card["family"],
        "family_label": card["family_label"],
        "kind_label": kind_label(card["change_kind"], card.get("kind_label")),
        "change_kind": card["change_kind"],
        "legacy": legacy_of(card),
        "targets": target_rows(card),
        "fill": card.get("fill"),
        "title": card["title"],
        "reason": card["reason"],
        "section": card.get("wiring_key"),
        "metric": card["metric"],
        "scope": card["scope"],
        "rank": card.get("rank"),
        # one card, one number: the stored engine result of the chosen version (Tự tạo's figure)
        "predicted_summary": result_store.summary(block),
        "result": block,
        # F7.1 / F7.4: forecast.metrics of the chosen version + the data day ("Số liệu đến")
        "forecast": (block or {}).get("forecast"),
        "data_through": (block or {}).get("data_through"),
        "floor_ok": card["floor"]["ok"],
        # P100: what the card costs over its own days (the result's Chi phí); "Chi phí" when > 0.
        "cost": (block or {}).get("cost_total"),
        # C2: the same cost as a rate and its days (per day x days = cost)
        "cost_days": ((block or {}).get("own") or {}).get("days"),
        "cost_per_day": result_store.cost_per_day(block),
        "plan": card["measurement_plan"]["label"],
        "stale": bool((meta or {}).get("stale")) or stale_why is not None,
        "stale_reason": (meta or {}).get("stale_reason") or stale_why,
        # F2: the shop's data is too old to forecast ({dataset, through} | None); not the
        # recompute flag above ("stale" = "Đang cập nhật")
        "data_stale": card.get("stale"),
        "computed_at": (card.get("freshness") or {}).get("computed_at"),
        "engine_version": (card.get("freshness") or {}).get("engine_version"),
        "bundle": card.get("bundle", False),
        "sent_at": None if p.sent_at is None else p.sent_at.isoformat() + "Z",
        # P100 Part S: a running card whose variations were all stopped ("Đã ngừng theo dõi")
        "stock_untracked": bool((meta or {}).get("stock_untracked")),
    }


#: Internals a seller never sees (ADR-121 d.1: "ranges and results, never the model or method").
_SELLER_HIDDEN_TOP = (
    "model_version",
    "rank_inputs",
    "candidate_extra",
    "gap_pct",
    "generated_at",
    "rank",
)
_SELLER_HIDDEN_LIFT = ("factor", "source", "range_scale", "gap_bucket", "sim")


def _scrub(out: dict[str, Any]) -> dict[str, Any]:
    """Drop the internals from one evaluation (a card, or one of its versions)."""
    out = {k: v for k, v in out.items() if k not in _SELLER_HIDDEN_TOP}
    pred = dict(out.get("predicted") or {})
    pred.pop("model_version", None)
    pred.pop("sim", None)
    lift = dict(pred.get("lift") or {})
    for k in _SELLER_HIDDEN_LIFT:
        lift.pop(k, None)
    if "predicted" in out:
        pred["lift"] = lift
        out["predicted"] = pred
    plan = dict(out.get("measurement_plan") or {})
    for k in ("mde_14", "mde_28", "mde_at_plan", "mde_max", "alpha", "power", "baseline_days"):
        plan.pop(k, None)
    if "measurement_plan" in out:
        out["measurement_plan"] = plan
    return out


def seller_view(card: dict[str, Any]) -> dict[str, Any]:
    """The card as the client's manager sees it: certain, predicted range ("dự kiến"), five
    numbers, floor, plan label and execution sheet -- without the model version, calibration
    source / factor, simulation run or ranking internals; each version likewise."""
    out = _scrub(dict(card))
    if out.get("versions"):
        out["versions"] = [_scrub(dict(v)) for v in out["versions"]]
    return out


XEP_THEO = ("diem", "gmv_per_day", "profit_per_day", "bien", "orders", "aov")


def _xep_key(card: dict[str, Any], xep_theo: str) -> float:
    block = result_store.version_result(card, 1)
    if xep_theo == "gmv_per_day":
        return -(result_store.per_day(block, "gmv") or 0.0)
    if xep_theo == "profit_per_day":
        return -(result_store.per_day(block, "profit") or 0.0)
    if xep_theo == "bien":
        return -(card["rank_inputs"]["kpi_p25"].get("bien", 0.0))
    if xep_theo == "orders":
        return -(result_store.p50(block, "orders") or 0.0)
    if xep_theo == "aov":
        return -(card["rank_inputs"]["kpi_p25"].get("aov", 0.0))
    return float((card.get("rank") or {}).get("position", 10**6))


#: What a journey row carries beyond its type and time: the read-back's observation and the
#: impact reading (never the method, the controls or the standard error).
_JOURNEY_FIELDS: dict[str, tuple[str, ...]] = {
    EVENT_VERIFIED: ("change_kind", "expected", "observed", "observed_at", "executed_at"),
    EVENT_MISMATCH: ("change_kind", "expected", "observed", "observed_at", "executed_at"),
    EVENT_NOT_SEEN: ("change_kind", "expected", "executed_at", "deadline"),
    EVENT_IMPACT_PRELIMINARY: ("impact_pct", "confidence", "reason", "post_days", "bundle"),
    EVENT_IMPACT_FINAL: ("impact_pct", "confidence", "reason", "post_days", "bundle"),
}


def journey_payload(event_type: str, payload: Mapping[str, Any] | None) -> dict[str, Any] | None:
    fields = _JOURNEY_FIELDS.get(event_type)
    if fields is None or not payload:
        return None
    return {k: payload[k] for k in fields if k in payload}


async def verification_states(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """``pending`` | ``verified`` | ``mismatch`` | ``not_seen`` per executed card whose changes
    the Connector can read back (a card with none, or not yet executed, has no entry)."""
    if not card_ids:
        return {}
    rows = (
        await session.execute(
            select(CardEvent.card_id, CardEvent.event_type, CardEvent.payload).where(
                CardEvent.shop_id == shop_id,
                CardEvent.card_id.in_(list(card_ids)),
                CardEvent.event_type.in_(
                    [EVENT_EXECUTED, EVENT_VERIFIED, EVENT_MISMATCH, EVENT_NOT_SEEN]
                ),
            )
        )
    ).all()
    readable: Counter[uuid.UUID] = Counter()
    seen: dict[uuid.UUID, Counter[str]] = {}
    for r in rows:
        if r.event_type == EVENT_EXECUTED:
            # an execution marked "no read-back" (an imported card done before Juli) is never
            # checked by the Connector (`verification.pending_changes` skips it), so it must not
            # wait in Thực hiện as "pending" either
            if (r.payload or {}).get(verification.NO_READBACK_FLAG) is False:
                continue
            kind = ((r.payload or {}).get("change") or {}).get("change_kind")
            if kind in verification.CHANGE_KINDS:
                readable[r.card_id] += 1
        else:
            seen.setdefault(r.card_id, Counter())[r.event_type] += 1
    out: dict[uuid.UUID, str] = {}
    for cid, n in readable.items():
        c = seen.get(cid, Counter())
        if c[EVENT_MISMATCH]:
            out[cid] = EVENT_MISMATCH
        elif c[EVENT_NOT_SEEN]:
            out[cid] = EVENT_NOT_SEEN
        elif c[EVENT_VERIFIED] >= n:
            out[cid] = EVENT_VERIFIED
        else:
            out[cid] = "pending"
    return out


async def list_cards(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    audience: str,
    family: str | None = None,
    section: str | None = None,
    status: str | None = None,
    xep_theo: str = "diem",
    product_id: str | None = None,
    queue: str = "top",
    now: datetime | None = None,
) -> dict[str, Any]:
    """:func:`_list_cards` through the shop's read cache (B8 A9): served from the stored result
    while the shop's ``data_version`` has not moved, computed (and stored) otherwise."""
    from juli_backend.services.shopee_recommendations import precompute

    return await precompute.read(
        session,
        shop_id,
        precompute.CARDS,
        precompute.cards_params(
            audience=audience,
            family=family,
            section=section,
            status=status,
            xep_theo=xep_theo,
            product_id=product_id,
            queue=queue,
            now=now,
        ),
        lambda: _list_cards(
            session,
            shop_id,
            audience=audience,
            family=family,
            section=section,
            status=status,
            xep_theo=xep_theo,
            product_id=product_id,
            queue=queue,
            now=now,
        ),
    )


async def _list_cards(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    audience: str,
    family: str | None = None,
    section: str | None = None,
    status: str | None = None,
    xep_theo: str = "diem",
    product_id: str | None = None,
    queue: str = "top",
    now: datetime | None = None,
) -> dict[str, Any]:
    """The cards. Default (``queue="top"``): one open card per product -- the one with
    ``product_queue`` 1 (the Quyết định view); cards that are closed or not about one product
    stay. ``queue="all"`` or a ``product_id`` returns every card (of that product): the Sản phẩm
    page, each with its place in the queue."""
    if xep_theo not in XEP_THEO:
        raise ProposalError(ERROR_BAD_INPUT, 422, f"xep_theo must be one of {list(XEP_THEO)}")
    if queue not in ("top", "all"):
        raise ProposalError(ERROR_BAD_INPUT, 422, 'Hàng đợi chỉ nhận "top" hoặc "all".')
    # ETL-R5 (D708 ask 5): decision_cards once the shop is mirrored, the legacy rows before
    src = await card_source.source(session, shop_id)
    rows = await src.list_cards(session)
    expired = await src.expired_card_ids(session)
    metas = await src.card_metas(session, [p for p, _ in rows])
    states = await verification_states(session, shop_id, [p.id for p, _ in rows])
    measuring = await product_queue.measuring(
        session,
        shop_id,
        _naive(now or datetime.now(UTC)),
        None if product_id is None else [product_id],
    )
    measured = await shown_measurements(session, shop_id, [p.id for p, _ in rows])
    plan_codes_ = await plan_codes.plan_codes_for(
        session, shop_id, [p.lever_plan_id for p, _ in rows]
    )
    out: list[tuple[dict[str, Any], dict[str, Any]]] = []
    behind = 0
    views = await job_view.for_cards(
        session,
        shop_id,
        [p.id for p, _ in rows],
        frozenset(p.id for p, _ in rows if p.status == STATUS_EXECUTED),
    )
    jobs_by_card = {
        p.id: {
            "job": views[p.id]["job"],
            "can_mark_done": p.status == STATUS_APPROVED and views[p.id]["has_forward"],
        }
        for p, _ in rows
    }
    life = await lifecycle_sweep.card_facts(session, shop_id, rows, metas=metas)
    today = lifecycle.vn_day(_naive(now or datetime.now(UTC)))
    for p, card in rows:
        gone = str(p.id) in expired
        if audience == "seller" and _hidden_from_seller(p, gone):
            continue
        if product_id is not None and p.item_id != product_id:
            continue
        if product_id is None and queue == "top" and (p.product_queue or 1) > 1:
            behind += 1
            continue
        if family and card["family"] != family:
            continue
        if section and card.get("wiring_key") != section:
            continue
        fields = lifecycle_sweep.api_fields(life.get(p.id), today, card.get("change_kind"))
        # L11: a lifecycle state (closed, overdue, live, ...) filters as well as a status
        if status and status not in ("expired" if gone else p.status, fields["state"]):
            continue
        meta = metas.get(p.id, {})
        summary = _summary(p, card, meta, measuring, plan_codes_, measured.get(str(p.id)))
        summary.update(fields)
        summary["verification"] = {"state": states.get(p.id)}
        summary.update(jobs_by_card[p.id])
        if audience == "seller":
            rank_ = card.get("rank") or {}
            summary["rank"] = {
                "position": rank_.get("position"),
                "explore": bool(rank_.get("explore")),
            }
        out.append((summary, card))
    if product_id is not None:
        out.sort(key=lambda t: (t[0]["product_queue"] or 10**6, _xep_key(t[1], xep_theo)))
    else:
        out.sort(key=lambda t: (_xep_key(t[1], xep_theo), t[0]["id"]))
    summaries = [s for s, _ in out]
    groups: dict[str, int] = Counter(s["family"] for s in summaries)
    sections: dict[str, int] = Counter(s["section"] or "-" for s in summaries)
    return {
        "platform": "shopee",
        "xep_theo": xep_theo,
        "cards": summaries,
        "queue": queue if product_id is None else "product",
        "counts": {
            "family": dict(groups),
            "section": dict(sections),
            "total": len(summaries),
            "queued_behind": behind,
        },
    }


async def _proposal(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID
) -> tuple[ShopProposal, dict[str, Any]]:
    p = await session.scalar(
        select(ShopProposal).where(ShopProposal.id == card_id, ShopProposal.shop_id == shop_id)
    )
    card = await store.card_payload(session, shop_id, card_id) if p is not None else None
    if p is None or card is None:
        raise ProposalError(ERROR_UNKNOWN_CARD, 404)
    return p, card


async def _job_rows(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID
) -> list[dict[str, Any]]:
    """The card's fill jobs as plain dicts, oldest first (``before_values`` is read from the job
    itself or its payload: the Connector adds it to the job JSON). Every version and status is
    kept: what the Connector captured before the first write stays true after a cancel (F1.8)."""
    rows = list(
        await session.scalars(
            select(ShopeeFillJob)
            .where(ShopeeFillJob.shop_id == shop_id, ShopeeFillJob.proposal_id == card_id)
            .order_by(ShopeeFillJob.version, ShopeeFillJob.seq)
        )
    )
    return [
        {"before_values": getattr(j, "before_values", None), "payload": j.payload or {}}
        for j in rows
    ]


async def _job_fields(session: AsyncSession, shop_id: uuid.UUID, p: ShopProposal) -> dict[str, Any]:
    """K3 / K4: the card's current job and whether Đã làm is offered."""
    done = frozenset([p.id]) if p.status == STATUS_EXECUTED else frozenset()
    got = (await job_view.for_cards(session, shop_id, [p.id], done))[p.id]
    return {
        "job": got["job"],
        "can_mark_done": p.status == STATUS_APPROVED and bool(got["has_forward"]),
    }


async def card_detail(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID, *, audience: str
) -> dict[str, Any]:
    src = await card_source.source(session, shop_id)  # ETL-R5: the read only
    p = await src.row(session, card_id)
    card = await src.card_payload(session, card_id) if p is not None else None
    if p is None or card is None:
        raise ProposalError(ERROR_UNKNOWN_CARD, 404)
    meta = await src.card_meta(session, card_id)
    if audience == "seller" and _hidden_from_seller(p, _is_expired(p, meta)):
        raise ProposalError(ERROR_UNKNOWN_CARD, 404)
    events = (
        await session.execute(
            select(
                CardEvent.event_type,
                CardEvent.occurred_at,
                CardEvent.reason_code,
                CardEvent.payload,
            )
            .where(CardEvent.shop_id == shop_id, CardEvent.card_id == card_id)
            .order_by(CardEvent.occurred_at)
        )
    ).all()
    view = (
        await measurement_view.views(
            session, shop_id, [p.id], await measurement_states(session, shop_id, [p.id])
        )
    )[p.id]
    full = {**card, "code": p.code, "product_queue": p.product_queue}
    full["versions"] = versions.versions_of(full)
    if full.get("execution_sheet") and p.status in (STATUS_APPROVED, STATUS_EXECUTED):
        # the Connector's captured "before" of the fill jobs completes the sheet (X2)
        full["execution_sheet"] = sheet_mod.with_job_before(
            full["execution_sheet"], await _job_rows(session, shop_id, card_id)
        )
    out = {
        **_summary(
            p,
            full,
            meta,
            await product_queue.measuring(
                session, shop_id, _naive(datetime.now(UTC)), [p.item_id] if p.item_id else []
            ),
            await plan_codes.plan_codes_for(session, shop_id, [p.lever_plan_id]),
            view.meta,
        ),
        "reverted": meta.get("reverted"),
        "revert": await revert_fill.revert_state(session, shop_id, card_id),
        **await _job_fields(session, shop_id, p),
        "card": seller_view(full) if audience == "seller" else full,
        "journey": [
            {
                "event": e.event_type,
                "at": e.occurred_at.isoformat(),
                "reason_code": e.reason_code,
                "payload": journey_payload(e.event_type, e.payload),
            }
            for e in events
            # a reading the card may not show (unconfirmed, reverted, another card's start)
            if e.event_type not in measurement_view.IMPACT_EVENTS
            or view.shows_reading(e.occurred_at, e.payload)
        ],
    }
    life = await lifecycle_sweep.card_facts(session, shop_id, [(p, card)], metas={p.id: meta})
    out.update(
        lifecycle_sweep.api_fields(life.get(p.id), lifecycle.vn_today(), card.get("change_kind"))
    )
    approved = await _approved_with(session, shop_id, card_id)
    if approved is not None:
        out["approved_with"] = approved
    states = await verification_states(session, shop_id, [card_id])
    out["verification"] = {"state": states.get(card_id)}
    return out


# ----------------------------------------------------------------------------- what-if


def _merge_inputs(base: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for k, v in new.items():
        merged[k] = v
    return merged


async def recompute(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    inputs: dict[str, Any],
    *,
    now: datetime,
    record: bool = True,
    actor: str = ACTOR_SELLER,
    version: int | None = None,
) -> dict[str, Any]:
    """Recompute the whole card with other inputs (every input change recomputes everything,
    contract 7) on the SAME history window the card was proposed on; records `whatif_adjusted`.
    ``version`` (1-based, default 1) names the version the inputs move; only that version is
    recomputed, the others come back as frozen."""
    now = _naive(now)
    p, card = await _proposal(session, shop_id, card_id)
    card = {**card, "code": p.code, "product_queue": p.product_queue}
    if p.status in (STATUS_EXECUTED, STATUS_WITHDRAWN, "superseded"):
        raise ProposalError("reco_card_closed", 409, f"a {p.status} card can no longer be adjusted")
    check_title_input(card, inputs)
    as_of = date.fromisoformat(card["as_of"])
    env = await load_env(session, shop_id, as_of=as_of, now=now)
    if env is None:
        raise ProposalError(ERROR_NO_DATA, 409, "Shop chưa có số liệu Shopee.")
    new_card = recompute_card(env, card, inputs, now=now, version=version)
    if new_card is None:
        raise ProposalError(ERROR_BAD_INPUT, 422, "Các giá trị này chưa tính được.")
    # one card, one number: the moved version's engine result (what the seller sees and ranks)
    number = int(new_card.get("version") or version or 1)
    [blocks] = await result_store.compute_many(
        session, shop_id, env, [result_store.Job(new_card, wanted=[number])], now=now
    )
    result_store.write_into(new_card, blocks)
    if blocks.get(number) is not None:  # the top level is the moved version
        new_card[result_store.KEY] = blocks[number]
    result_store.rank_from_results(new_card)
    if record:
        subject = (
            ("item", card["scope"]["product_ids"][0])
            if card["scope"]["product_ids"]
            else ("shop", "")
        )
        await store.write_event(
            session,
            shop_id,
            card_id,
            event_type=EVENT_WHATIF_ADJUSTED,
            actor=actor,
            occurred_at=now,
            dedup_key=f"whatif:{card_id}:{uuid.uuid4()}",
            code=p.code,
            payload={
                "version": new_card.get("version", 1),
                "inputs": inputs,
                "before_inputs": versions.versions_of(card)[(version or 1) - 1].get("inputs")
                or card["inputs"],
                "dprofit_month_p50": result_store.p50(blocks.get(number), "profit"),
                "floor_ok": new_card["floor"]["ok"],
            },
            family=card["family"],
            card=card,
            change_kind=card["change_kind"],
            subject=subject,
        )
    return new_card


def check_title_input(card: Mapping[str, Any], inputs: Mapping[str, Any]) -> None:
    """A title input is refused above ``MAX_TITLE_CHARS`` with a 422."""
    if card.get("change_kind") != "title" or "title" not in inputs:
        return
    n = len(str(inputs["title"] or "").strip())
    if n == 0 or n > config.MAX_TITLE_CHARS:
        raise ProposalError(
            "reco_title_length",
            422,
            f"the title has {n} characters; it must have 1 to {config.MAX_TITLE_CHARS}",
        )


def recompute_card(
    env: RecoEnv,
    card: dict[str, Any],
    inputs: dict[str, Any],
    *,
    now: datetime,
    version: int | None = None,
    rebuild_versions: bool = False,
    keep_parts: bool = False,
) -> dict[str, Any] | None:
    """The card evaluated again. ``version`` moves that version's inputs and replaces only that
    version in ``versions``; ``rebuild_versions`` regenerates every alternative (a replacement
    card made after an import changed the numbers)."""
    if card["family"] == "mega_sale":
        return _recompute_mega(env, card, inputs, now)
    vlist = versions.versions_of(card)
    number = version or 1
    if not 1 <= number <= len(vlist):
        raise ProposalError("reco_version_unknown", 422, f"Thẻ có {len(vlist)} phương án.")
    cand = candidate_of_card(card)
    cand.inputs = _merge_inputs(vlist[number - 1].get("inputs") or cand.inputs, inputs)
    row_targets = vlist[number - 1].get(multi.KEY)
    if row_targets:  # P97 D85.13: one card, a row per target
        out = multi.recompute(env, row_targets, inputs, now=now, merge_inputs=_merge_inputs)
    else:
        out = build_card(env, cand, now=now)
    if out is None:
        return None
    parts = out.pop(
        "_parts", None
    )  # the plan's joint layer asks for them (keep_parts), nobody stores them
    out["id"] = card["id"]
    out["code"] = card.get("code")
    out["rank"] = card.get("rank")
    out["metric"] = card["metric"]
    out["wiring"] = card["wiring"]
    if cand.kind == combo.KIND:  # a combo is named by its products, not by the generic label
        out["title"] = manual.combo_title(env, cand)
    for key in ("origin", "created_by", "primary", "acknowledged_breaches"):
        if key in card:  # who made the card travels with every recompute
            out[key] = card[key]
    if rebuild_versions:
        out["versions"] = versions.build_versions(env, cand, out, now=now)
    else:
        label = vlist[number - 1].get("label") or versions.DEFAULT_LABEL
        code = vlist[number - 1].get("code")
        old = vlist[number - 1]
        new = versions.version_of(out, number, label, code=code)
        # the manual fields (P98: and the builder spec the plan reads back)
        for key in ("index", "chosen", "change_kind", "items", "extra", "spec", multi.KEY):
            if key in old:
                new[key] = old[key]
        if "title" in old:
            new["title"] = out["title"]
        if "metrics" in old:
            new["metrics"] = manual.metrics_of(out)
        vlist[number - 1] = new
        out["versions"] = vlist
    out["version"] = number
    versions.annotate_same_notes(out["versions"])
    if keep_parts and parts:
        out["_parts"] = parts
    return out


def refresh_card(env: RecoEnv, card: dict[str, Any], *, now: datetime) -> dict[str, Any] | None:
    """Every version of the card evaluated again on ``env`` with its OWN inputs (a manual card
    keeps its variants; the engine's alternatives are not regenerated). The top level is V1."""
    if card["family"] == "mega_sale":
        return _recompute_mega(env, card, {}, now)
    cur: dict[str, Any] = card
    vlist = versions.versions_of(card)
    for n in range(len(vlist), 0, -1):  # descending: the top level ends as version 1
        if vlist[n - 1].get("status") == versions.STATUS_REFUSED and n > 1:
            continue
        res = recompute_card(env, cur, {}, now=now, version=n)
        if res is None:
            if n == 1:
                return None
            old = versions.versions_of(cur)
            old[n - 1] = versions.refused_version(
                n, old[n - 1].get("label") or "", old[n - 1].get("inputs") or {}, "no_longer_valid"
            )
            cur = {**cur, "versions": old}
            continue
        cur = res
    return cur


def _recompute_mega(
    env: RecoEnv, card: dict[str, Any], inputs: dict[str, Any], now: datetime
) -> dict[str, Any] | None:
    children = children_from_card(card)
    ids = [c["child_id"] for c in card["children"]]
    sources = [c.get("source_card_id") for c in card["children"]]
    remove = set(inputs.get("remove", []))
    edits = inputs.get("children", {})
    keep = [(c, i, s) for c, i, s in zip(children, ids, sources, strict=True) if i not in remove]
    for c, i, _ in keep:
        if i in edits:
            c.inputs = _merge_inputs(c.inputs, edits[i])
    cap = inputs.get("budget_cap_per_day", card["inputs"].get("budget_cap_per_day"))
    out = build_mega_card(
        env,
        [c for c, _, _ in keep],
        window_from_card(card),
        now=now,
        budget_cap_per_day=None if cap is None else Decimal(str(cap)),
        child_ids=[i for _, i, _ in keep],
        source_card_ids=[s for _, _, s in keep],
    )
    if out is not None:
        out["id"] = card["id"]
        out["code"] = card.get("code")
        out["rank"] = card.get("rank")
        out["versions"] = [versions.version_of(out, 1, versions.DEFAULT_LABEL)]
        out["version"] = 1
    return out


async def _requeue(session: AsyncSession, p: ShopProposal, now: datetime) -> None:
    """A status changed: renumber the product's queue (the next card moves up)."""
    if p.item_id:
        await product_queue.requeue_products(session, p.shop_id, [p.item_id], now)


async def requeue(session: AsyncSession, shop_id: uuid.UUID, *, now: datetime) -> int:
    """The idempotent re-queue the beat / Ops can run: returns how many cards changed place."""
    return await product_queue.requeue_shop(session, shop_id, _naive(now))


async def backfill_codes(session: AsyncSession, shop_id: uuid.UUID, *, now: datetime) -> int:
    """Code the Shopee proposals that predate migration 116 (created_at order; idempotent)."""
    return await codes.backfill_codes(session, shop_id, _naive(now))


# ---------------------------------------------------------------------------- publish


async def publish(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: list[uuid.UUID] | None, *, now: datetime
) -> list[str]:
    """Ops sends draft cards to the client (`draft` -> `sent`); None = every draft."""
    now = _naive(now)
    out: list[str] = []
    rows = await store.list_cards(session, shop_id, statuses=[STATUS_DRAFT])
    for p, _ in rows:
        if card_ids is not None and p.id not in card_ids:
            continue
        await proposals.send(session, p, now=now)
        out.append(str(p.id))
    return out


#: Why Ops takes a card off the list ("Gỡ thẻ"): not fitting, a duplicate, already done outside
#: Juli, anything else; ``reset`` = the owner reset the Thực hiện board (``board_reset``).
WITHDRAW_REASONS: tuple[str, ...] = (
    "not_fit",
    "duplicate",
    "done_outside",
    "other",
    proposals.REASON_RESET,
)


async def _detach_from_plan(
    session: AsyncSession, p: ShopProposal, now: datetime, *, force: bool = False
) -> None:
    """A planned card leaves its draft plan before it is withdrawn (a confirmed plan keeps it,
    unless ``force``: the owner's board reset takes it out of any plan)."""
    row = await session.scalar(
        select(ShopRecoPlanCard).where(
            ShopRecoPlanCard.shop_id == p.shop_id,
            ShopRecoPlanCard.proposal_id == p.id,
            ShopRecoPlanCard.removed_at.is_(None),
        )
    )
    plan = await session.get(ShopRecoPlan, row.plan_id) if row is not None else None
    if not force and (row is None or plan is None or plan.status != PLAN_DRAFT):
        raise ProposalError(
            "reco_card_in_confirmed_plan",
            409,
            "the card belongs to a confirmed plan: take it out of the plan first",
        )
    if row is not None:
        row.removed_at = now
    if plan is not None:
        plan.updated_at = now
    await proposals.plan_detach(
        session, p, prior_status=row.prior_status if row is not None and not force else None
    )
    await store.set_meta(session, p.shop_id, p.id, {"plan_id": None})
    if plan is not None:
        from juli_backend.services.shopee_recommendations import plans

        await plans.mirror(session, plan)


async def withdraw(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    *,
    now: datetime,
    reason_code: str | None = None,
    note: str | None = None,
    by: str | None = None,
) -> None:
    """Ops takes a card off the list: it closes as ``withdrawn`` (a planned card leaves its
    draft plan first), the reason is kept on the card, and the product's next card moves up.
    ``reason_code = "reset"`` (the owner's board reset) also takes a planned card out of a
    confirmed plan and an executed card out of its running measurement."""
    reason = reason_code or "other"
    if reason not in WITHDRAW_REASONS:
        raise ProposalError(
            ERROR_BAD_INPUT, 422, f"reason_code must be one of {list(WITHDRAW_REASONS)}"
        )
    now = _naive(now)
    p, _ = await _proposal(session, shop_id, card_id)
    reset = reason == proposals.REASON_RESET
    executed = p.status == STATUS_EXECUTED
    if p.status == STATUS_PLANNED:
        await _detach_from_plan(session, p, now, force=reset)
    await proposals.withdraw(session, p, now=now, reason=reason)
    await fill_queue.cancel_open_jobs(session, shop_id, card_id, now=now)  # F1.2
    if executed:  # a reset executed card leaves its running measurement (never calibrates)
        await change_sets.drop_card(session, shop_id, card_id, now=now)
    await store.set_meta(
        session,
        shop_id,
        card_id,
        {
            "withdrawn": {
                "reason_code": reason,
                "note": (note or "").strip()[:300] or None,
                "by": by,
                "at": now.isoformat(),
            }
        },
    )
    await _requeue(session, p, now)


# ---------------------------------------------------------------------------- decide


def _subject_of(card: dict[str, Any], card_id: uuid.UUID) -> tuple[str, str]:
    items = card["scope"]["product_ids"]
    return ("item", str(items[0])) if items else ("shop", str(card_id))


def _final_vs_default(card: dict[str, Any], final: dict[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in (final or {}).items():
        base = card["inputs"].get(k)
        if (
            isinstance(v, int | float)
            and isinstance(base, int | float)
            and not isinstance(v, bool)
            and base
        ):
            out[k] = float(v) / float(base)
    return out


async def decide(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    *,
    decision: str,
    user_id: uuid.UUID,
    now: datetime,
    inputs: dict[str, Any] | None = None,
    reason_code: str | None = None,
    note: str | None = None,
    chosen_version: int = 1,
    chosen_versions: list[int] | None = None,
    acknowledge_breaches: bool = False,
) -> dict[str, Any]:
    """The client's decision in the app: ``approve`` one version of the card (``chosen_version``,
    default 1; optionally with adjusted what-if inputs), ``request_change`` or ``dismiss``
    (ADR-107 reason, optional). ``chosen_versions`` (P94) approves several versions as Nhóm A
    when the card can have more than one live value. The chosen version is recorded on the
    approval snapshot and in the card events."""
    now = _naive(now)
    p, card = await _proposal(session, shop_id, card_id)
    code = p.code
    subject = _subject_of(card, card_id)
    result = await _decide(
        session, shop_id, card_id, p, card, subject, decision, user_id, now, inputs,
        reason_code, note, chosen_version, code, acknowledge_breaches, chosen_versions,
    )  # fmt: skip
    await _requeue(session, p, now)
    return result


_EXCLUSIVE_KINDS = frozenset({"title", "price", "cover", "description", "main_image", "discount"})


def _one_live_value(card: dict[str, Any]) -> bool:
    """P94: title, price, cover, one discount, one budget or ROAS cannot share a group."""
    kind = str(card.get("change_kind") or "")
    return kind in _EXCLUSIVE_KINDS or "budget" in kind or "roas" in kind


async def _decide(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    p: ShopProposal,
    card: dict[str, Any],
    subject: tuple[str, str],
    decision: str,
    user_id: uuid.UUID,
    now: datetime,
    inputs: dict[str, Any] | None,
    reason_code: str | None,
    note: str | None,
    chosen_version: int,
    code: str | None,
    acknowledge_breaches: bool = False,
    chosen_versions: list[int] | None = None,
) -> dict[str, Any]:
    if decision == "approve":
        vlist = versions.versions_of(card)
        picked = list(dict.fromkeys(chosen_versions or [chosen_version]))
        if not picked:
            picked = [chosen_version]
        for version in picked:
            if not 1 <= version <= len(vlist):
                raise ProposalError("reco_version_unknown", 422, f"Thẻ có {len(vlist)} phương án.")
            if vlist[version - 1].get("status") == versions.STATUS_REFUSED:
                raise ProposalError(
                    "reco_version_unavailable",
                    422,
                    f"version {version} is {vlist[version - 1].get('status')} "
                    "and cannot be approved",
                )
        if len(picked) > 1 and _one_live_value(card):
            raise ProposalError(
                "reco_group_exclusive",
                422,
                "this card can keep only one live value; approve the next option as the next group",
            )
        chosen_version = picked[0]
        chosen = vlist[chosen_version - 1]
        final_card = versions.overlay(card, chosen) if chosen_version != 1 else card
        if inputs:
            final_card = (
                await recompute(
                    session,
                    shop_id,
                    card_id,
                    inputs,
                    now=now,
                    record=False,
                    version=chosen_version,
                )
                or final_card
            )
        breaches = versions.breaches_of(final_card)
        if breaches and not acknowledge_breaches:
            kinds = ", ".join(sorted({b["type"] for b in breaches}))
            raise ProposalError(
                "reco_breach_not_acknowledged",
                422,
                f"this version breaches the {kinds}; send acknowledge_breaches to approve it "
                f"({len(breaches)} breach(es): {breaches})",
            )
        acknowledged = (
            {"by": str(user_id), "at": now.isoformat(), "breaches": breaches} if breaches else None
        )
        vcode = chosen.get("code") or (code and codes.version_code(code, chosen_version))
        group = None
        if len(picked) > 1:
            group = {
                "name": "A",
                "versions": picked,
                "version_codes": [
                    (vlist[n - 1].get("code") or (code and codes.version_code(code, n)))
                    for n in picked
                ],
            }
        snapshot_extra = {
            "code": code,
            "chosen_version": chosen_version,
            "chosen_version_code": vcode,
            "chosen_inputs": final_card["inputs"],
            "chosen_change": final_card["change"],
            "acknowledged_breaches": acknowledged,
            **({"group": group} if group else {}),
        }
        approval = await proposals.record_approval(
            session,
            p,
            decision=STATUS_APPROVED,
            channel="in_app",
            decided_at=now,
            now=now,
            decided_by_user_id=user_id,
            note=note,
            snapshot_extra=snapshot_extra,
        )
        final = {
            "inputs": final_card["inputs"],
            "execution_sheet": final_card["execution_sheet"],
            "change": final_card["change"],
        }
        await store.write_event(
            session,
            shop_id,
            card_id,
            event_type=EVENT_ACCEPTED,
            actor=ACTOR_SELLER,
            occurred_at=now,
            dedup_key=keys.accepted(approval.id),
            code=code,
            payload={
                "approval_id": str(approval.id),
                "code": code,
                "chosen_version": chosen_version,
                "chosen_version_code": vcode,
                **({"group": group} if group else {}),
                "acknowledged_breaches": acknowledged,
                "final": final if (inputs or chosen_version != 1) else None,
                "approved_with": {
                    "inputs": final_card["inputs"],
                    "execution_sheet": final_card["execution_sheet"],
                },
                "final_vs_default": _final_vs_default(card, inputs or {}),
            },
            family=card["family"],
            card=card,
            change_kind=card["change_kind"],
            subject=subject,
        )
        await store.set_meta(
            session,
            shop_id,
            card_id,
            {
                "approved_at": now.isoformat(),
                "chosen_version": chosen_version,
                "acknowledged_breaches": acknowledged,
                **({"group": group} if group else {}),
            },
        )
        await result_store.freeze_at_approval(session, shop_id, card_id, card, chosen_version)
        await fill_queue.enqueue_after_decision(
            session, shop_id=shop_id, proposal_id=card_id, picked=picked,
            final_card=final_card, group_name=str(group["name"]) if group else None, now=now,
        )  # fmt: skip
        return {
            "id": str(card_id),
            "code": code,
            "status": p.status,
            "approval_id": str(approval.id),
            "chosen_version": chosen_version,
            **({"group": group} if group else {}),
        }
    if decision == "request_change":
        approval = await proposals.record_approval(
            session,
            p,
            decision=STATUS_CHANGES_REQUESTED,
            channel="in_app",
            decided_at=now,
            now=now,
            decided_by_user_id=user_id,
            note=note,
        )
        await store.write_event(
            session,
            shop_id,
            card_id,
            event_type=EVENT_EDITED,
            actor=ACTOR_SELLER,
            occurred_at=now,
            dedup_key=f"edited:{approval.id}",
            code=code,
            payload={"request": note or "", "approval_id": str(approval.id)},
            family=card["family"],
            card=card,
            change_kind=card["change_kind"],
            subject=subject,
        )
        return {"id": str(card_id), "status": p.status, "approval_id": str(approval.id)}
    if decision == "dismiss":
        dcode = reason_code or "unspecified"
        if dcode not in DISMISS_REASON_CODES:
            raise ProposalError(
                ERROR_BAD_INPUT, 422, f"reason_code must be one of {list(DISMISS_REASON_CODES)}"
            )
        approval = await proposals.record_approval(
            session,
            p,
            decision=STATUS_REJECTED,
            channel="in_app",
            decided_at=now,
            now=now,
            decided_by_user_id=user_id,
            note=note or dcode,
            # a card sent back for a change can still be dropped by the seller
            from_states=frozenset({STATUS_SENT, STATUS_CHANGES_REQUESTED}),
        )
        await store.write_event(
            session,
            shop_id,
            card_id,
            event_type=EVENT_DISMISSED,
            actor=ACTOR_SELLER,
            occurred_at=now,
            dedup_key=keys.dismissed(card_id),
            code=p.code,
            payload={"approval_id": str(approval.id)},
            family=card["family"],
            card=card,
            change_kind=card["change_kind"],
            subject=subject,
            reason_code=dcode,
        )
        return {
            "id": str(card_id),
            "status": p.status,
            "approval_id": str(approval.id),
            "reason_code": dcode,
        }
    raise ProposalError(
        ERROR_BAD_INPUT, 422, "Quyết định phải là approve, request_change hoặc dismiss."
    )


async def expire_old(
    session: AsyncSession, shop_id: uuid.UUID, *, now: datetime, days: int = 7
) -> int:
    """A card sent ``days`` ago or more with no decision expires (ADR-107 4, owner #184): an
    ``expired`` journey event, and the proposal closes as ``withdrawn`` with reason ``expired``.
    So every reader of open cards (Đề xuất, locks, duplicates, the product queue, the plan, the
    refresh job) drops it, and the card reads ``expired`` in the seller's history. Only ``sent``
    cards: planned, approved and sent-back ones stay. Returns how many expired."""
    now = _naive(now)
    n = 0
    for p, card in await store.list_cards(session, shop_id, statuses=[STATUS_SENT]):
        if p.sent_at is None or now - p.sent_at < timedelta(days=days):
            continue
        await session.refresh(p, with_for_update=True)
        if p.status != STATUS_SENT:  # answered while this run was reading
            continue
        await store.write_event(
            session,
            shop_id,
            p.id,
            event_type=EVENT_EXPIRED,
            actor=ACTOR_SYSTEM,
            occurred_at=now,
            dedup_key=keys.expired(p.id),
            code=p.code,
            payload={"sent_at": p.sent_at.isoformat()},
            family=card["family"],
            card=card,
            change_kind=card["change_kind"],
            subject=_subject_of(card, p.id),
        )
        await proposals.withdraw(session, p, now=now)
        await store.set_meta(
            session,
            shop_id,
            p.id,
            {
                "withdrawn": {
                    "reason_code": store.EXPIRED_REASON,
                    "note": None,
                    "by": ACTOR_SYSTEM,
                    "at": now.isoformat(),
                }
            },
        )
        await _requeue(session, p, now)
        n += 1
    return n


async def reopen_expired(
    session: AsyncSession, shop_id: uuid.UUID, p: ShopProposal, *, now: datetime
) -> bool:
    """The seller's own import answers a card that expired unanswered (b1201d-fix1 D3): it is
    ``sent`` again from ``now``, so the import records the decision and the execution exactly as
    before the card could expire. The ``expired`` event stays in the journey. Any other withdrawn
    card (Ops, a board reset) is left alone. Returns whether it reopened."""
    meta = await store.card_meta(session, shop_id, p.id)
    if not _is_expired(p, meta):
        return False
    now = _naive(now)
    await proposals.reopen_expired(session, p, now=now)
    await store.set_meta(
        session,
        shop_id,
        p.id,
        {"withdrawn": None, "reopened": {"from": store.EXPIRED_REASON, "at": now.isoformat()}},
    )
    await session.flush()
    return True


# --------------------------------------------------------------------------- executed


async def _final_override(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID
) -> dict[str, Any] | None:
    ev = await session.scalar(
        select(CardEvent)
        .where(
            CardEvent.shop_id == shop_id,
            CardEvent.card_id == card_id,
            CardEvent.event_type == EVENT_ACCEPTED,
        )
        .order_by(CardEvent.occurred_at.desc())
    )
    final = (ev.payload or {}).get("final") if ev else None
    return final


async def _approved_with(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID
) -> dict[str, Any] | None:
    """The inputs and the execution sheet the card was approved with (stored on the `accepted`
    event, so the sheet a person follows is the one for the approved inputs)."""
    ev = await session.scalar(
        select(CardEvent)
        .where(
            CardEvent.shop_id == shop_id,
            CardEvent.card_id == card_id,
            CardEvent.event_type == EVENT_ACCEPTED,
        )
        .order_by(CardEvent.occurred_at.desc())
    )
    if ev is None:
        return None
    payload = ev.payload or {}
    if payload.get("approved_with"):
        return dict(payload["approved_with"])
    final = payload.get("final")
    return (
        None
        if not final
        else {"inputs": final["inputs"], "execution_sheet": final["execution_sheet"]}
    )


async def _chosen(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID
) -> tuple[int | None, str | None]:
    """(chosen version, its code) from the card's latest `accepted` event."""
    ev = await session.scalar(
        select(CardEvent)
        .where(
            CardEvent.shop_id == shop_id,
            CardEvent.card_id == card_id,
            CardEvent.event_type == EVENT_ACCEPTED,
        )
        .order_by(CardEvent.occurred_at.desc())
    )
    payload = (ev.payload or {}) if ev else {}
    return payload.get("chosen_version"), payload.get("chosen_version_code")


async def _forward_job(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID, kinds: Sequence[str]
) -> ShopeeFillJob | None:
    """The newest forward fill job of the card for these job kinds (``None`` when it has none)."""
    rows = await session.scalars(
        select(ShopeeFillJob)
        .where(
            ShopeeFillJob.shop_id == shop_id,
            ShopeeFillJob.proposal_id == card_id,
            ShopeeFillJob.kind.in_(list(kinds)),
        )
        .order_by(ShopeeFillJob.version.desc(), ShopeeFillJob.seq.desc())
    )
    return next((j for j in rows if not fill_queue.is_aux(j)), None)


async def replan(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    *,
    start: date,
    end: date | None = None,
    now: datetime,
) -> dict[str, Any]:
    """D375 / L2: re-plan a quá hạn card to new dates. The overdue marker goes, its history stays
    (``lifecycle.replanned``); refused when the card is not quá hạn, the start is in the past (VN),
    or an open twin took its product meanwhile (the duplicate rule still holds)."""
    p, card = await _proposal(session, shop_id, card_id)
    meta = await store.card_meta(session, shop_id, card_id)
    life = lifecycle.facts_meta(meta)
    if p.status != STATUS_APPROVED or "overdue_since" not in life or "closed_at" in life:
        raise ProposalError(lifecycle.ERROR_ILLEGAL, 409, "Chỉ thẻ quá hạn mới lên lịch lại được.")
    moment = _naive(now)
    if start < lifecycle.vn_day(moment) or (end is not None and end < start):
        raise ProposalError(ERROR_BAD_INPUT, 422, "Ngày lên lịch lại không hợp lệ.")
    target = (
        lifecycle.STATE_SCHEDULED if start > lifecycle.vn_day(moment) else lifecycle.STATE_APPROVED
    )
    await lifecycle_sweep.guard(session, shop_id, p, card, target, now=moment)
    if await store.find_open_duplicate(session, shop_id, card, exclude_id=p.id) is not None:
        raise ProposalError(ERROR_DUPLICATE_OPEN, 409, "Sản phẩm đã có thẻ cùng thay đổi đang mở.")
    await store.set_meta(
        session, shop_id, p.id, lifecycle.replan_patch(meta, planned_end=end, now=moment)
    )
    await proposals.replan(session, p, start=start, now=moment)
    await session.flush()
    return {"id": str(p.id), "planned_start": start.isoformat()}


async def mark_executed(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    *,
    now: datetime,
    executed_at: datetime | None = None,
    user_id: uuid.UUID | None = None,
    staff_id: uuid.UUID | None = None,
    voucher_id: str | None = None,
    code: str | None = None,
    object_id: str | None = None,
    evidence_ref: str | None = None,
    payload_extra: Mapping[str, Any] | None = None,
    auto_plan: bool = False,
) -> dict[str, Any]:
    """ "Đã làm" (K1): ``object_id`` is Shopee's numeric id; ``code`` is what the person typed (a
    non-digit ``voucher_id`` / ``object_id`` is routed to it). A read-back is always queued: by
    id (the Connector's ``captured_ref``), else the typed code, else the name of the card's spec.

    A person saved the change in Seller Centre. Records the execution
    (ADR-118) and one `executed` event per change in the sheet, each carrying
    ``change = {change_kind, target, expected}`` for the Connector's read-back."""
    now = _naive(now)
    when = _naive(executed_at) if executed_at else now
    p, card = await _proposal(session, shop_id, card_id)
    if p.status != STATUS_APPROVED:
        raise ProposalError("proposal_bad_state", 409, f"a {p.status} card cannot be marked done")
    # G2: closed -> executed, or a non-native card held until its start, is refused (409)
    await lifecycle_sweep.guard(session, shop_id, p, card, lifecycle.STATE_EXECUTED, now=now)
    life = lifecycle.facts_meta(await store.card_meta(session, shop_id, card_id))
    approved = await _approved_with(session, shop_id, card_id)
    sheet = (approved or {}).get("execution_sheet") or card["execution_sheet"]
    changes = [dict(c) for c in sheet["changes"]]
    actor_id = user_id or staff_id
    when_day = lifecycle.vn_day(when)  # L5: the VN business day of the execution
    if auto_plan and p.lever_plan_id is None and actor_id and when_day >= lifecycle.vn_day(now):
        # Option B (2026-11-16): a card executed from Thực hiện outside any plan joins the plan of
        # the month, so the Kế hoạch (and its Excel) lists it
        from juli_backend.services.shopee_recommendations import executed_plans

        await executed_plans.attach_executed(
            session,
            shop_id,
            p,
            key=f"{executed_plans.KEY_MONTH}:{when_day:%Y-%m}",
            on=when_day,
            actor=manual.Actor("seller" if user_id else "staff", actor_id),
            now=now,
        )
    # an execution recorded after the fact (an import) has nothing "after" to read back
    readback = (payload_extra or {}).get(verification.NO_READBACK_FLAG) is not False
    typed_id, typed_code = None, None
    for raw in (object_id, voucher_id, code):
        got_id, got_code = fill_refs.split_ref(raw)
        typed_id, typed_code = typed_id or got_id, typed_code or got_code
    for c in changes:
        if not readback:
            continue
        kind = c["change_kind"]
        if kind == "voucher":
            job_kinds: tuple[str, ...] = ("voucher",)
        elif kind in revert_fill.COMBO_CHANGE_KINDS:  # no combo list reader: ids only (E109)
            job_kinds = ("combo",)
        elif kind in revert_fill.PROGRAMME_KINDS:
            job_kinds = (kind,)
        else:
            continue
        job = await _forward_job(session, shop_id, card_id, job_kinds)
        cap_id, cap_code = fill_refs.split_ref(job.captured_ref if job else None)
        ref_id, ref_code = typed_id or cap_id, typed_code or cap_code
        name = str(((job.payload or {}) if job else {}).get("name") or p.code or "")
        if kind == "voucher":
            kept = {k: v for k, v in c.get("target", {}).items() if k != "voucher_id"}
            c["target"] = {**kept, **fill_refs.voucher_target(ref_id, ref_code, name)}
            # F2.3 / E46: the person changed the form by hand: the saved form's values are what
            # the read-back must find; the card's own are kept beside them
            seen = await fill_queue.seen_voucher_values(session, shop_id, card_id)
            seen = {k: v for k, v in seen.items() if k in c["expected"] and c["expected"][k] != v}
            if seen:
                c["card_expected"] = {k: c["expected"][k] for k in seen}
                c["expected"] = {**c["expected"], **seen}
        elif kind in revert_fill.COMBO_CHANGE_KINDS:
            c["target"] = {
                **c.get("target", {}),
                **fill_refs.object_target("combo_id", "combo_name", ref_id, name),
            }
        else:
            c["target"] = {
                **c.get("target", {}),
                **fill_refs.object_target("id", "name", ref_id, name),
            }
        if ref_code and kind != "voucher":
            c["target"] = {**c["target"], "code": ref_code}
    role = "client_representative" if user_id is not None else "juli_operator"
    execution = await proposals.record_execution(
        session,
        p,
        executed_at=when,
        executor_role=role,
        channel="in_app" if user_id else "ops",
        now=now,
        executed_by_user_id=user_id,
        recorded_by_user_id=user_id,
        recorded_by_staff_id=staff_id,
        evidence_ref=evidence_ref,
    )
    subject = _subject_of(card, card_id)
    chosen_version, chosen_code = await _chosen(session, shop_id, card_id)
    # the card joins the change set of its product (or the shop) for that day; a running
    # measurement of the same product is joined into one group, not cut (F7.6)
    cset = await change_sets.attach_execution(session, shop_id, p, card, executed_at=when, now=now)
    await running.regroup(session, shop_id, now)
    plan_code = (
        (await plan_codes.plan_codes_for(session, shop_id, [p.lever_plan_id])).get(p.lever_plan_id)
        if p.lever_plan_id
        else None
    )
    for n, change in enumerate(changes):
        await store.write_event(
            session,
            shop_id,
            card_id,
            event_type=EVENT_EXECUTED,
            actor=ACTOR_SELLER if user_id else ACTOR_SYSTEM,
            occurred_at=when,
            dedup_key=f"assisted:{card_id}:{execution.id}:{n}",
            code=p.code,
            payload={
                "chosen_version": chosen_version or 1,
                "chosen_version_code": chosen_code,
                "change": change,
                "execution_id": str(execution.id),
                "executor_role": role,
                "bundle": card.get("bundle", False),
                "change_set": str(cset.id),
                "plan_id": None if p.lever_plan_id is None else str(p.lever_plan_id),
                "plan_code": plan_code,
                **(payload_extra or {}),
            },
            family=card["family"],
            card=card,
            change_kind=card["change_kind"],
            subject=subject,
        )
    meta_patch: dict[str, Any] = {"executed_at": when.isoformat()}
    if life.get("overdue_since") is not None:  # a late execution of a quá hạn card (D375)
        meta_patch.update(
            lifecycle.replan_patch(
                await store.card_meta(session, shop_id, card_id),
                planned_end=life.get("planned_end"),
                now=now,
            )
        )
    await store.set_meta(session, shop_id, card_id, meta_patch)
    await revert_fill.queue_readback_after_executed(session, shop_id, card_id, now=now)  # F3.2
    await _requeue(session, p, now)  # executed closes the card for the queue at once
    from juli_backend.services.shopee_recommendations import plans

    plan_done = await plans.on_executed(session, shop_id, p, now=now)
    if auto_plan and p.lever_plan_id is not None and not plan_done:
        from juli_backend.services.shopee_recommendations import executed_plans

        plan_row = await session.get(plans.ShopRecoPlan, p.lever_plan_id)
        if plan_row is not None and (plan_row.aggregate or {}).get("plan_key"):
            await executed_plans.refresh(session, shop_id, plan_row.id, now=now)
    return {
        "id": str(card_id),
        "code": p.code,
        "plan_code": plan_code,
        "status": p.status,
        "execution_id": str(execution.id),
        "events": len(changes),
        "change_set": change_sets.to_json(cset, now=now),
        "plan_executed": plan_done,
    }


#: Event types that make up a card's status history for the export.
_HISTORY_FIELDS = ("chosen_version", "chosen_version_code", "inputs", "before_inputs", "version")


async def mark_reverted(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    *,
    now: datetime,
    user_id: uuid.UUID | None = None,
    staff_id: uuid.UUID | None = None,
    note: str | None = None,
    manual: bool = False,
) -> dict[str, Any]:
    """ "Đã hoàn tác": a person undid an executed card in Seller Centre and says so. Records one
    ``reverted`` event (who, when), stops the card's measurement the way the board reset does
    (``change_sets.drop_card``: its change set keeps the history, never reads, never calibrates)
    and marks the card so ``measure.run_learning`` leaves its observations out
    (``store.reset_card_ids``). The card stays ``executed`` (history is kept). Juli never claims
    the revert: this is only called when the person confirms."""
    now = _naive(now)
    p, card = await _proposal(session, shop_id, card_id)
    if p.status != STATUS_EXECUTED:
        raise ProposalError(
            "proposal_bad_state", 409, f"a {p.status} card cannot be marked as reverted"
        )
    meta = await store.card_meta(session, shop_id, card_id)
    if meta.get("reverted"):
        raise ProposalError("reco_already_reverted", 409, "the card is already marked as reverted")
    # F3.1: with revert jobs the Connector's read-back must show the original first; the owner's
    # fallback ``manual`` keeps today's flow (Connector off)
    state = await revert_fill.revert_state(session, shop_id, card_id)
    if state is not None and not state["ready"] and not manual:
        raise ProposalError(revert_fill.ERROR_NOT_CONFIRMED, 409, "revert not confirmed")
    actor = ACTOR_SELLER if user_id else ACTOR_SYSTEM
    by = f"user:{user_id}" if user_id else f"staff:{staff_id}"
    executed_at = meta.get("executed_at")
    await store.write_event(
        session,
        shop_id,
        card_id,
        event_type=EVENT_REVERTED,
        actor=actor,
        occurred_at=now,
        dedup_key=f"reverted:{card_id}:{executed_at or 'x'}",
        code=p.code,
        payload={
            "by": by,
            "at": now.isoformat(),
            "note": (note or "").strip()[:300] or None,
            "executed_at": executed_at,
        },
        family=card["family"],
        card=card,
        change_kind=card["change_kind"],
        subject=_subject_of(card, card_id),
    )
    dropped = await change_sets.drop_card(session, shop_id, card_id, now=now, reverted=True)
    await fill_queue.cancel_open_jobs(session, shop_id, card_id, now=now)  # F1.2
    await store.set_meta(
        session,
        shop_id,
        card_id,
        {"reverted": {"by": by, "at": now.isoformat(), "note": (note or "").strip()[:300] or None}},
    )
    await _requeue(session, p, now)
    return {
        "id": str(card_id),
        "code": p.code,
        "status": p.status,
        "reverted": True,
        "reverted_at": now.isoformat(),
        "change_sets_left": dropped,
    }


async def card_by_code(
    session: AsyncSession, shop_id: uuid.UUID, code: str, *, audience: str = "ops"
) -> dict[str, Any]:
    """One card by its code (``JC-2611-0007``, or a version code ``JC-2611-0007-V2``): everything a
    row of the later Excel export needs -- the versions with their inputs and numbers, the
    chosen version, the inputs before and after, the status history and the verification state."""
    parsed = codes.parse_code(code)
    if parsed is None:
        raise ProposalError(ERROR_UNKNOWN_CARD, 404)
    base, wanted = parsed
    p = await session.scalar(
        select(ShopProposal).where(ShopProposal.shop_id == shop_id, ShopProposal.code == base)
    )
    payload = await store.card_payload(session, shop_id, p.id) if p is not None else None
    if p is None or payload is None:
        raise ProposalError(ERROR_UNKNOWN_CARD, 404)
    meta = await store.card_meta(session, shop_id, p.id)
    expired = _is_expired(p, meta)
    if audience == "seller" and _hidden_from_seller(p, expired):
        raise ProposalError(ERROR_UNKNOWN_CARD, 404)
    card = {**payload, "code": base, "product_queue": p.product_queue}
    vlist = versions.versions_of(card)
    for v in vlist:
        v["code"] = v.get("code") or codes.version_code(base, int(v["version"]))
    events = (
        await session.execute(
            select(
                CardEvent.event_type,
                CardEvent.occurred_at,
                CardEvent.actor,
                CardEvent.reason_code,
                CardEvent.payload,
            )
            .where(CardEvent.shop_id == shop_id, CardEvent.card_id == p.id)
            .order_by(CardEvent.occurred_at)
        )
    ).all()
    chosen_n, chosen_code = await _chosen(session, shop_id, p.id)
    approved = await _approved_with(session, shop_id, p.id)
    shown = vlist[(chosen_n or 1) - 1] if 0 < (chosen_n or 1) <= len(vlist) else vlist[0]
    verification_ = (await verification_states(session, shop_id, [p.id])).get(p.id)
    history = [
        {
            "event": e.event_type,
            "at": e.occurred_at.isoformat(),
            "actor": e.actor,
            "reason_code": e.reason_code,
            "payload": {
                **(journey_payload(e.event_type, e.payload) or {}),
                **{k: e.payload[k] for k in _HISTORY_FIELDS if e.payload and k in e.payload},
            },
        }
        for e in events
        if e.event_type != "proposed"
    ]
    out: dict[str, Any] = {
        "code": base,
        "id": str(p.id),
        "status": "expired" if expired else p.status,
        "cycle": p.cycle,
        "family": card["family"],
        "change_kind": card["change_kind"],
        "title": card["title"],
        "product_id": p.item_id,
        "product_queue": p.product_queue,
        "origin": card.get("origin") or store.ORIGIN_ENGINE,
        "plan_id": None if p.lever_plan_id is None else str(p.lever_plan_id),
        "plan_code": (
            (await plan_codes.plan_codes_for(session, shop_id, [p.lever_plan_id])).get(
                p.lever_plan_id
            )
            if p.lever_plan_id
            else None
        ),
        "planned_date": p.planned_start.isoformat() if p.planned_start else None,
        "groups": (meta or {}).get("groups"),
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "sent_at": p.sent_at.isoformat() if p.sent_at else None,
        "supersedes_code": card.get("supersedes_code"),
        "versions": [_version_brief(v) for v in vlist],
        "chosen_version": chosen_n,
        "chosen_version_code": chosen_code,
        "inputs": {
            "default": card["inputs"],
            "chosen": shown.get("inputs"),
            "approved": (approved or {}).get("inputs"),
        },
        "change": {
            "target": (shown.get("change") or {}).get("target"),
            "before": (shown.get("change") or {}).get("before"),
            "after": (shown.get("change") or {}).get("after"),
        },
        "status_history": [
            {"event": "proposed", "at": events[0].occurred_at.isoformat() if events else None},
            *history,
        ],
        "verification": {"state": verification_},
        "card": seller_view(card) if audience == "seller" else card,
    }
    if wanted is not None:
        if not 1 <= wanted <= len(vlist):
            raise ProposalError(ERROR_UNKNOWN_CARD, 404)
        out["selected_version"] = vlist[wanted - 1]
    return out


async def learning_overview(session: AsyncSession, shop_id: uuid.UUID) -> dict[str, Any]:
    from juli_backend.services.shopee_recommendations import learning

    states = await store.load_calibrations(session, shop_id)
    acceptance = await store.load_acceptance(session, shop_id)
    manual_acceptance = await store.load_acceptance(session, shop_id, origin="manual")
    observations = await store.load_observations(session, shop_id)
    sim = await store.load_sim(session, shop_id)
    return {
        "calibration": learning.coverage_report(states),
        "calibration_manual": learning.coverage_report(learning.calibrate(observations, "manual")),
        "acceptance": acceptance.json(),
        "acceptance_manual": manual_acceptance.json(),
        "sim": None if sim is None else sim.summary(),
        "note": "Chấp nhận / bỏ qua chỉ đổi giá trị mặc định và thứ tự xếp hạng, không phải bằng "
        "chứng hiệu quả.",
    }


__all__ = [
    "learning_overview",
    "seller_view",
    "KINDS",
    "ACTOR_JULI",
    "GenerationReport",
    "build_candidates",
    "card_by_code",
    "card_detail",
    "decide",
    "expire_old",
    "generate_cards",
    "list_cards",
    "mark_executed",
    "publish",
    "recompute",
    "requeue",
    "backfill_codes",
    "short_id",
    "withdraw",
    "WITHDRAW_REASONS",
]
