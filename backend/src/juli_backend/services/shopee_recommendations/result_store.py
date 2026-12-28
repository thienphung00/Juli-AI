"""One card, one number (owner, 2026-11-14): the simulation result stored on the card.

Every screen reads the same figure for a card: the engine result (``integrate.evaluate``, the one
path Tự tạo and Kế hoạch use) of each of its versions, stored on the card as ``result``. The money
layer (``predicted.money_per_month``) no longer drives anything the seller sees or any total.

**Where it lives.** A card is frozen in its ``proposed`` event (append-only, ADR-121 d.3), so the
result computed when the card is made is written into that payload (``card["versions"][n]
["result"]``, and ``card["result"]`` for version 1). A later recomputation (the data changed, the
engine changed, the ``recompute_card_results`` command) cannot touch the event: it is kept in the
card's ``action_cards.metadata_json`` under ``results`` (version number -> block), which
:func:`apply` lays over the payload whenever the store reads a card. The first time an approved /
executed card is recomputed, the result it was approved with is kept as ``result_at_approval``
(measurement compares the reading with what the client approved, never with a later figure).

**Freshness.** A block carries ``inputs_hash`` = the version's spec, the engine version and the
inputs fingerprint of the card's scope on the block's own ``as_of`` (``freshness.fingerprint``:
costs, VAT, fees, rules, exclusions, the last order days). A new day of orders leaves it fresh; a
correction or a new engine version makes it stale. ``is_fresh`` is what the plan asks before it
reuses a stored result; the refresh job (``refresh_shop``) recomputes the stale ones.

**Block** (``block_of``): ``estimable``, ``basis``, ``reason`` / ``message`` (not estimable ->
"Chưa ước tính được"), ``own`` (dates, days, Δ gmv / profit / orders P10 / P50 / P90 over the
version's own days, ``cost_total``), ``roi``, ``margin``, ``break_even_orders``, ``option`` (the
builder's wire ``OptionResult`` JSON: the card page draws Tự tạo's result card from it), ``core``
(the exact Decimals the plan rebuilds the ``OptionResult`` from), ``targets`` (one core per target
of a many-target version), ``start``, ``as_of``, ``computed_at``, ``engine_version``,
``inputs_hash``.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.money import opt_decimal
from juli_backend.core.observability import describe_error as describe
from juli_backend.domains.decisions import facade as decisions
from juli_backend.models.models import ActionCard
from juli_backend.models.shop_proposals import (
    STATUS_APPROVED,
    STATUS_CHANGES_REQUESTED,
    STATUS_DRAFT,
    STATUS_EXECUTED,
    STATUS_PLANNED,
    STATUS_SENT,
    ShopProposal,
)
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_recommendations import config, forecast, freshness, versions
from juli_backend.services.shopee_recommendations.env import RecoEnv

if TYPE_CHECKING:
    from juli_backend.services.shopee_builder.context import BuilderContext
    from juli_backend.services.shopee_builder.engine.contract import OptionResult, Scenario

logger = logging.getLogger(__name__)

KEY = "result"
META_RESULTS = "results"
AT_APPROVAL = "result_at_approval"
#: per version, the engine versions that computed an ads card's break-even ROAS (survives the
#: per-version overwrite of ``results``): ``{"<n>": [{engine_version, break_even_roas, ...}]}``
META_HISTORY = "results_history"
HISTORY_KEEP = 50
#: bump = every stored result is recomputed by the refresh job (the start-up / daily job), the
#: cards themselves are not re-issued; until then the stored one keeps showing
RESULT_SCHEMA = "card-result/2"  # F1 / F2: hiện tại = the last 30 days, forecast/2
NOT_ESTIMABLE_TEXT = "—"
#: C1: estimable, but the expected change is smaller than the metric's normal swing (F5)
WITHIN_NOISE_TEXT = "Trong biên dao động"
NOT_COMPUTED = "not_computed"
#: Statuses whose cards keep a live result (``recompute_card_results`` and the refresh job).
NON_TERMINAL = (
    STATUS_DRAFT,
    STATUS_SENT,
    STATUS_CHANGES_REQUESTED,
    STATUS_PLANNED,
    STATUS_APPROVED,
    STATUS_EXECUTED,
)
#: Statuses of a card nobody approved yet (Chat reads its stored forecast).
OPEN = (STATUS_DRAFT, STATUS_SENT, STATUS_CHANGES_REQUESTED)
#: Statuses whose approval-time result is kept before any recomputation.
APPROVED_LIKE = (STATUS_APPROVED, STATUS_EXECUTED)
COLUMNS = (("p10", "low"), ("p50", "likely"), ("p90", "high"))
METRICS = {"gmv": "gmv", "profit": "profit", "orders": "orders"}


def engine_version() -> str:
    return f"{config.ENGINE_VERSION}+{RESULT_SCHEMA}"


# ------------------------------------------------------------------- the OptionResult as JSON


def _s(x: Decimal | None) -> str | None:
    return None if x is None else format(x, "f")


def _scenario_core(s: Scenario | None) -> dict[str, Any] | None:
    if s is None:
        return None
    return {
        "views": _s(s.views),
        "clicks": _s(s.clicks),
        "orders": _s(s.orders),
        "gmv": _s(s.gmv),
        "profit": _s(s.profit),
        "offer_cost": _s(s.offer_cost),
        "revenue_offer_cost": _s(s.revenue_offer_cost),
    }


def core_of(r: OptionResult) -> dict[str, Any]:
    """The exact figures of an ``OptionResult`` (Decimals as strings) -- what the plan needs to
    rebuild it (``option_of``) and count the card on its days, to the đồng."""
    from juli_backend.services.shopee_builder.engine_families.evidence import evidence_json

    return {
        "kind": r.kind,
        "label": r.label,
        "days": r.days,
        "horizon": r.horizon,
        "drivers": list(r.drivers),
        "estimable": r.estimable,
        "basis": r.basis,
        "before": _scenario_core(r.before),
        "low": _scenario_core(r.low),
        "likely": _scenario_core(r.likely),
        "high": _scenario_core(r.high),
        "cost_total": _s(r.cost_total),
        "campaign_spend": _s(r.campaign_spend),
        # #78 / #87: the offers the cost is made of (``option_of`` reads them back)
        "offers": [
            {
                "label": o.label,
                "expected_uses": _s(o.expected_uses),
                "per_use": _s(o.per_use),
                "total": _s(o.total),
                "max_discount": None
                if o.max_discount is None
                else {
                    "cap": _s(o.max_discount.cap),
                    "binding_orders": o.max_discount.binding_orders,
                    "qualifying_orders": o.max_discount.qualifying_orders,
                },
            }
            for o in r.offers
        ],
        "break_even_orders": _s(r.break_even_orders),
        "break_even_aov": _s(r.break_even_aov),
        "notes": list(r.notes),
        "evidence": [evidence_json(e) for e in r.evidence],
        "days_with_data": r.days_with_data,
        "window_days": r.window_days,
        "margin_basis": None
        if r.margin_basis is None
        else {
            "profit": _s(r.margin_basis.profit),
            "net_revenue": _s(r.margin_basis.net_revenue),
            "gmv": _s(r.margin_basis.gmv),
        },
    }


def _basis_of(raw: Mapping[str, Any] | None) -> Any:
    from juli_backend.services.shopee_builder.engine.contract import MarginBasis

    if not raw:
        return None
    net, gmv = opt_decimal(raw.get("net_revenue")), opt_decimal(raw.get("gmv"))
    if net is None or gmv is None:
        return None
    return MarginBasis(profit=opt_decimal(raw.get("profit")), net_revenue=net, gmv=gmv)


def _scenario_of(raw: Mapping[str, Any] | None) -> Scenario | None:
    from juli_backend.services.shopee_builder.engine.contract import Scenario

    if raw is None:
        return None
    return Scenario(
        views=opt_decimal(raw.get("views")),
        clicks=opt_decimal(raw.get("clicks")),
        orders=opt_decimal(raw.get("orders")) or Decimal(0),
        gmv=opt_decimal(raw.get("gmv")) or Decimal(0),
        profit=opt_decimal(raw.get("profit")),
        offer_cost=opt_decimal(raw.get("offer_cost")) or Decimal(0),
        revenue_offer_cost=opt_decimal(raw.get("revenue_offer_cost")) or Decimal(0),
    )


def _max_discount_of(raw: Mapping[str, Any] | None) -> Any:
    from juli_backend.services.shopee_builder.engine.contract import MaxDiscount

    if not raw or raw.get("cap") is None:
        return None
    return MaxDiscount(
        cap=Decimal(str(raw["cap"])),
        binding_orders=int(raw.get("binding_orders") or 0),
        qualifying_orders=int(raw.get("qualifying_orders") or 0),
    )


def option_of(core: Mapping[str, Any]) -> OptionResult:
    """The ``OptionResult`` a stored ``core`` was taken from (scenarios, days, cost, basis)."""
    from juli_backend.services.shopee_builder.engine.contract import OfferLine, OptionResult
    from juli_backend.services.shopee_builder.engine_families.evidence import evidence_of_json

    before = _scenario_of(core["before"])
    assert before is not None
    return OptionResult(
        kind=str(core["kind"]),
        label=str(core.get("label") or ""),
        days=int(core["days"]),
        horizon=core.get("horizon") or "duration",
        drivers=tuple(core.get("drivers") or ()),
        estimable=bool(core["estimable"]),
        basis=core.get("basis") or "not_estimable",
        before=before,
        low=_scenario_of(core.get("low")),
        likely=_scenario_of(core.get("likely")),
        high=_scenario_of(core.get("high")),
        build_up=(),
        cost_total=opt_decimal(core.get("cost_total")) or Decimal(0),
        campaign_spend=opt_decimal(core.get("campaign_spend")),
        break_even_orders=opt_decimal(core.get("break_even_orders")),
        break_even_aov=opt_decimal(core.get("break_even_aov")),
        notes=tuple(core.get("notes") or ()),
        margin_basis=_basis_of(core.get("margin_basis")),
        days_with_data=int(core.get("days_with_data") or 0),
        window_days=int(core.get("window_days") or 0),
        evidence=tuple(evidence_of_json(e) for e in core.get("evidence") or ()),
        offers=tuple(
            OfferLine(
                label=str(o.get("label") or ""),
                expected_uses=opt_decimal(o.get("expected_uses")) or Decimal(0),
                per_use=opt_decimal(o.get("per_use")) or Decimal(0),
                total=opt_decimal(o.get("total")) or Decimal(0),
                max_discount=_max_discount_of(o.get("max_discount")),
            )
            for o in core.get("offers") or ()
        ),
    )


# ------------------------------------------------------------------------------ the block


def _delta(r: OptionResult, name: str) -> dict[str, Any] | None:
    """``{p10, p50, p90}`` of one metric over the result's own days (column - before)."""
    if not r.estimable or r.likely is None:
        return None
    out: dict[str, Any] = {}
    for q, col in COLUMNS:
        s: Scenario | None = getattr(r, col)
        a = None if s is None else getattr(s, name)
        b = getattr(r.before, name)
        out[q] = None if a is None or b is None else float(a - b)
    if name == "orders":
        from juli_backend.services.shopee_builder.engine.wire import round_count

        out = {q: round_count(v) for q, v in out.items()}
    if name == "profit" and out.get("p50") is None:
        from juli_backend.services.shopee_builder.reasons import reason_fields

        out.update(reason_fields("profit_cost_missing"))  # unpriced: say why, beside the nulls
    return out


def inputs_hash(
    spec_json: Mapping[str, Any] | None, env: RecoEnv, items: Sequence[str], as_of: date
) -> str:
    """The version's spec, the engine version and the scope's inputs fingerprint on ``as_of``."""
    blob = json.dumps(
        {
            "spec": spec_json,
            "engine": engine_version(),
            "inputs": freshness.fingerprint(env, list(items), as_of),
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(blob.encode()).hexdigest()[:20]


def block_of(
    result: OptionResult | None,
    *,
    reason: str | None,
    start: date | None,
    targets: Mapping[str, OptionResult | None] | None,
    as_of: date,
    now: datetime,
    hash_: str,
) -> dict[str, Any]:
    """The stored ``result`` of one version (see the module docstring)."""
    estimable = result is not None and result.estimable and result.likely is not None
    if result is not None and not estimable and reason is None:
        reason = "not_estimable"
    days = None if result is None else result.days
    dates = None
    if result is not None and start is not None:
        end = date.fromordinal(start.toordinal() + result.days - 1)
        dates = {"from": start.isoformat(), "to": end.isoformat(), "days": result.days}
    cost = None if result is None else float(result.cost_total)
    wire = None if result is None else result.json()
    be = None if result is None else result.break_even_orders
    return {
        "estimable": estimable,
        "not_estimable": not estimable,
        "basis": None if result is None else result.basis,
        "reason": None if estimable else (reason or "not_estimable"),
        "message": None if estimable else NOT_ESTIMABLE_TEXT,
        "own": {
            "dates": dates,
            "dated": start is not None,
            "days": days,
            "delta": None
            if not estimable or result is None
            else {k: _delta(result, f) for k, f in METRICS.items()},
            "cost_total": cost,
        },
        "cost_total": cost,
        "roi": None if wire is None else wire.get("roi"),
        "margin": None if wire is None else wire.get("margin"),
        "break_even_orders": None if be is None else float(math.ceil(float(be) - 1e-6)),
        "option": wire,
        "core": None if result is None else core_of(result),
        "targets": {t: (None if r is None else core_of(r)) for t, r in (targets or {}).items()},
        "start": None if start is None else start.isoformat(),
        "as_of": as_of.isoformat(),
        # F7.1 / F7.4: the card's forecast.metrics over its own days and the data day it is on
        "forecast": forecast.forecast_of(result, reason=reason, data_through=as_of),
        "data_through": as_of.isoformat(),
        "computed_at": now.isoformat(),
        "engine_version": engine_version(),
        "inputs_hash": hash_,
    }


def missing_block() -> dict[str, Any]:
    """A card whose result was never computed (before the recompute command ran)."""
    return {
        "estimable": False,
        "not_estimable": True,
        "basis": None,
        "reason": NOT_COMPUTED,
        "message": NOT_ESTIMABLE_TEXT,
        "own": {"dates": None, "dated": False, "days": None, "delta": None, "cost_total": None},
        "cost_total": None,
        "roi": None,
        "margin": None,
        "break_even_orders": None,
        "option": None,
        "core": None,
        "targets": {},
        "forecast": forecast.forecast_of(None, reason=NOT_COMPUTED, data_through=None),
        "data_through": None,
    }


# --------------------------------------------------------------------------- reading


def apply(card: dict[str, Any], meta: Mapping[str, Any] | None) -> dict[str, Any]:
    """The card as every screen reads it (in place, returned): its newest results laid over the
    frozen payload, and every hover sentence read from its saved reason code (owner #185)."""
    from juli_backend.services.shopee_builder import reasons

    _lay_results(card, meta)
    reasons.current_texts(card)
    return card


def _lay_results(card: dict[str, Any], meta: Mapping[str, Any] | None) -> None:
    stored = (meta or {}).get(META_RESULTS) or {}
    if meta and meta.get(AT_APPROVAL):
        card[AT_APPROVAL] = meta[AT_APPROVAL]
    if not stored:
        return
    stored = _with_original_forecast(stored, card.get(AT_APPROVAL))
    vlist = card.get("versions")
    if vlist:
        for v in vlist:
            got = stored.get(str(v.get("version")))
            if got is not None:
                v[KEY] = got
                _lay_forecast(v, got)
                align_spend(v, got)
                align_voucher(v, got)
    if stored.get("1") is not None:
        card[KEY] = stored["1"]
        _lay_forecast(card, stored["1"])
        align_spend(card, stored["1"])
        align_voucher(card, stored["1"])


def _with_original_forecast(
    stored: Mapping[str, Any], approved: Mapping[str, Any] | None
) -> Mapping[str, Any]:
    """F2: an approved card shows the forecast it was approved with (the approved version's
    ``forecast`` and its data day), whatever a later recomputation says."""
    n = str((approved or {}).get("version") or 1)
    if not approved or not approved.get("forecast") or not stored.get(n):
        return stored
    keep = {k: approved.get(k) for k in ("forecast", "data_through")}
    return {**stored, n: {**stored[n], **keep}}


def _lay_forecast(row: dict[str, Any], block: Mapping[str, Any]) -> None:
    """The block's ``forecast`` as the row's own key (a new key; the old keys stay)."""
    if block.get("forecast") is not None:
        row["forecast"] = block["forecast"]
        row["data_through"] = block.get("data_through")


def align_spend(row: dict[str, Any], block: Mapping[str, Any] | None) -> None:
    """C2 (batch-1117b): ONE cost per card. The certain layer's ``spend.card_dchi_per_day`` was
    the old window's orders x the discount, while the result's ``cost_total`` is the engine's
    expected cost over the card's own days (the figure every list, page and plan shows); two
    formulas gave two costs (voucher 119,769 vs 2,833 x 30). The spend line now reads the result:
    ``card_dchi_per_day`` = ``cost_total`` / its days, with ``card_days`` and ``card_cost_total``
    beside it, so per day x days IS the cost. A block with no cost leaves the line as it was."""
    spend = row.get("spend")
    cost = None if block is None else block.get("cost_total")
    days = ((block or {}).get("own") or {}).get("days")
    if not isinstance(spend, dict) or cost is None or not days:
        return
    per_day = float(cost) / int(days)
    spend["card_dchi_per_day"] = per_day
    spend["card_days"] = int(days)
    spend["card_cost_total"] = float(cost)
    now = spend.get("shop_chi_per_day_now")
    if now is not None:
        after = float(now) + per_day
        spend["shop_chi_per_day_after"] = after
        cap = spend.get("cap")
        spend["over_cap"] = None if cap is None else after > float(cap)


def align_voucher(row: dict[str, Any], block: Mapping[str, Any] | None) -> None:
    """Owner #116 / #78: ONE take-up and ONE number of uses per voucher. The card's voucher panel
    ("Dùng x / y lượt", cost per use, the take-up) reads the result's voucher offer -- the same
    figures the builder's voucher option shows (``outcome.voucher_detail_from_result``), never
    the certain layer's own count. A block without a voucher offer leaves the panel as it was."""
    from juli_backend.services.shopee_builder.outcome import voucher_detail_from_result

    certain = row.get("certain")
    option = None if block is None else block.get("option")
    if not isinstance(certain, dict) or not isinstance(option, Mapping):
        return
    detail = certain.get("voucher_detail")
    if not isinstance(detail, Mapping):
        return
    certain["voucher_detail"] = voucher_detail_from_result(detail, option)


def version_result(card: Mapping[str, Any], version: int | None = None) -> dict[str, Any] | None:
    """The stored result of ``version`` (default 1); ``None`` when none was computed."""
    n = version or 1
    for v in card.get("versions") or []:
        if int(v.get("version") or 0) == n and v.get(KEY):
            return dict(v[KEY])
    if n == 1 and card.get(KEY):
        return dict(card[KEY])
    return None


def p50(block: Mapping[str, Any] | None, metric: str) -> float | None:
    own = (block or {}).get("own") or {}
    return (((own.get("delta") or {}).get(metric)) or {}).get("p50")


def per_day(block: Mapping[str, Any] | None, metric: str) -> float | None:
    v = p50(block, metric)
    days = ((block or {}).get("own") or {}).get("days")
    return None if v is None or not days else v / int(days)


def cost_per_day(block: Mapping[str, Any] | None) -> float | None:
    """The card's cost per day of its own days (``cost_total`` / days): one cost, two readings."""
    cost = (block or {}).get("cost_total")
    days = ((block or {}).get("own") or {}).get("days")
    return None if cost is None or not days else float(cost) / int(days)


def summary(block: Mapping[str, Any] | None) -> dict[str, Any]:
    """``predicted_summary`` of the card list / page: the result's own-days band, or nulls with
    ``not_estimable`` and the reason."""
    b = block or missing_block()
    own = b.get("own") or {}
    d = own.get("delta") or {}

    # F5: a metric within normal swing is null on every screen, the builder's wire included (the
    # block's stored ``own.delta`` keeps the real value for the plan sums and the measurement)
    hidden = set(((b.get("option") or {}).get("within_noise")) or ())
    estimable = bool(b.get("estimable"))
    # C1: an estimable card whose every shown metric is within normal swing carries no amount; it
    # says so (the screen reads ``no_amount_reason``), never a bare blank under "Tăng GMV"
    blank = estimable and {"gmv", "profit", "orders"} <= hidden

    def band(m: str) -> dict[str, float | None]:
        got = {} if m in hidden else (d.get(m) or {})
        return {q: got.get(q) for q in ("p10", "p50", "p90")}

    return {
        "dgmv": band("gmv"),
        "dprofit": band("profit"),
        "dorders": band("orders"),
        # deprecated names (the band is for the card's own days, not a month)
        "dgmv_month": band("gmv"),
        "dprofit_month": band("profit"),
        "label": "Dự kiến",
        "effect_days": own.get("days"),
        "dates": own.get("dates"),
        "estimable": estimable,
        "not_estimable": not estimable,
        "within_noise": sorted(hidden),
        "no_amount_reason": WITHIN_NOISE_TEXT if blank else None,
        "reason": b.get("reason"),
        "message": b.get("message"),
        "basis": b.get("basis"),
        "roi": b.get("roi"),
        "margin": b.get("margin"),
        "break_even_orders": b.get("break_even_orders"),
    }


def is_fresh(
    block: Mapping[str, Any] | None,
    env: RecoEnv,
    card: Mapping[str, Any],
    *,
    same_day: bool = False,
) -> bool:
    """The stored block still answers on ``env``: same engine, same inputs on its own day.
    ``same_day``: also computed on ``env``'s own data day (a planned card, C3: a plan never shows
    a card on an older base)."""
    if not block or block.get("engine_version") != engine_version() or not block.get("as_of"):
        return False
    if same_day and block["as_of"] != env.as_of.isoformat():
        return False
    try:
        as_of = date.fromisoformat(str(block["as_of"]))
    except ValueError:
        return False
    if as_of > env.as_of:
        return False
    if as_of < env.as_of:  # F7.4: new data arrived since the block was computed
        return False
    spec_json = block.get("_spec")
    return block.get("inputs_hash") == inputs_hash(spec_json, env, scope_items(card), as_of)


def scope_items(card: Mapping[str, Any]) -> list[str]:
    return sorted({str(i) for i in (card.get("scope") or {}).get("product_ids") or []})


# ------------------------------------------------------------------------------ measuring


def measured_block(card: Mapping[str, Any]) -> dict[str, Any] | None:
    """The result a measurement is judged against: the one the card was approved with when kept,
    else the chosen (or first) version's stored result."""
    if card.get(AT_APPROVAL):
        return dict(card[AT_APPROVAL])
    return version_result(card, int(card.get("version") or 1)) or version_result(card, 1)


def _metric_of(col: Mapping[str, Any] | None, metric: str) -> Decimal | None:
    if col is None:
        return None
    views, clicks = opt_decimal(col.get("views")), opt_decimal(col.get("clicks"))
    orders, gmv = opt_decimal(col.get("orders")), opt_decimal(col.get("gmv"))
    if metric == "gmv":
        return gmv
    if metric == "orders":
        return orders
    if metric == "views":
        return views
    if metric == "ctr":
        return None if not views else rr.ctr(clicks, views)
    if metric == "ctor":
        return None if not clicks else rr.ctor(orders, clicks)
    if metric == "aov":
        return None if not orders else rr.aov(gmv, orders)
    return None


_BAND_EPS = 1e-6


def metric_band(block: Mapping[str, Any] | None, metric: str) -> dict[str, float] | None:
    """The result's relative change of ``metric`` (a fraction, like a measured ``impact_pct``):
    ``{p10, p50, p90}`` from the low / likely / high columns over the before column; ``None``
    when the result does not know that metric (not estimable, ads metrics)."""
    core = (block or {}).get("core")
    if not core or not (block or {}).get("estimable"):
        return None
    base = _metric_of(core.get("before"), metric)
    if base is None or base == 0:
        return None
    rel: list[float] = []
    for col in ("low", "likely", "high"):
        v = _metric_of(core.get(col), metric)
        if v is None:
            return None
        rel.append(float(v / base - 1))
    lo, hi = min(rel), max(rel)
    if hi - lo < _BAND_EPS and max(abs(r) for r in rel) < _BAND_EPS:
        return None  # the result keeps this metric unchanged: float noise, not a band
    return {"p10": lo, "p50": rel[1], "p90": hi}


def profit_band(block: Mapping[str, Any] | None, days: int | None) -> dict[str, float | None]:
    """The result's Δ lợi nhuận band over ``days`` (its own days spread evenly)."""
    own = (block or {}).get("own") or {}
    d = (own.get("delta") or {}).get("profit") or {}
    own_days = own.get("days")
    k = None if not days or not own_days else int(days) / int(own_days)

    def at(q: str) -> float | None:
        v = d.get(q)
        return None if v is None or k is None else float(v) * k

    return {"p10": at("p10"), "p50": at("p50"), "p90": at("p90")}


# ------------------------------------------------------------------------------- computing


@dataclass
class Job:
    """One card to compute: its payload and the versions wanted (default: every live one)."""

    card: dict[str, Any]
    wanted: Sequence[int] | None = None
    specs: dict[int, Any] = field(default_factory=dict)
    no_spec: set[int] = field(default_factory=set)
    #: versions whose spec was rebuilt from the card's candidate (no "Chọn" spec): their dates are
    #: the day they were computed, and a plan starts them on its own first day
    rebuilt: set[int] = field(default_factory=set)


def _version_numbers(card: Mapping[str, Any], wanted: Sequence[int] | None) -> list[int]:
    out = []
    for v in versions.versions_of(card):
        n = int(v["version"])
        if wanted is not None and n not in wanted:
            continue
        if v.get("status") == versions.STATUS_REFUSED:
            continue
        out.append(n)
    return out


def spec_of_version(
    card: Mapping[str, Any], n: int, today: date, variations: Mapping[str, Any] | None
) -> Any | None:
    """The builder spec of version ``n``: the one "Chọn" stored, else rebuilt from the card's
    candidate (``plan_aggregate.spec_of_candidate``); ``None`` = no spec (no result)."""
    from juli_backend.services.shopee_recommendations import plan_aggregate as pa
    from juli_backend.services.shopee_recommendations.mega import candidate_of_card

    if card.get("family") == "mega_sale":
        return None
    vlist = versions.versions_of(card)
    if not 1 <= n <= len(vlist):
        return None
    row = vlist[n - 1]
    try:
        cand = candidate_of_card(versions.overlay(card, row))
    except (KeyError, TypeError):
        return None
    return pa.spec_of_candidate(cand, today, row.get("spec"), variations)


def _set_specs(jobs: Sequence[Job], today: date, variations: Mapping[str, Any] | None) -> None:
    for j in jobs:
        vlist = versions.versions_of(j.card)
        for n in _version_numbers(j.card, j.wanted):
            spec = spec_of_version(j.card, n, today, variations)
            if spec is None:
                j.no_spec.add(n)
                continue
            j.specs[n] = spec
            if not vlist[n - 1].get("spec"):
                j.rebuilt.add(n)


def _items_of(jobs: Sequence[Job]) -> list[str]:
    out: list[str] = []
    for j in jobs:
        out += scope_items(j.card)
        for v in versions.versions_of(j.card):
            out += [str(i) for i in v.get("items") or []]
    return list(dict.fromkeys(out))


async def context_for(
    session: AsyncSession, shop_id: uuid.UUID, env: RecoEnv, jobs: Sequence[Job], *, now: datetime
) -> BuilderContext:
    """One builder context for every version of ``jobs`` (the specs are set on the jobs): the
    same context ``builder.build_context`` gives Tự tạo -- variations, reference orders, keyword
    volumes, the 90-day price response -- on a copy of ``env`` (the caller's env is not touched)."""
    from juli_backend.services.shopee_builder import service as builder

    work = copy.copy(env)
    variations = await builder.variation_rows_for(session, shop_id, work, _items_of(jobs))
    _set_specs(jobs, now.date(), variations)
    specs = [s for j in jobs for s in j.specs.values()]
    return await builder.build_context(session, shop_id, specs, as_of=work.as_of, now=now, env=work)


def evaluate_spec(
    ctx: BuilderContext,
    spec: Any,
    shop_id: uuid.UUID | str,
    card: Mapping[str, Any],
    *,
    now: datetime,
) -> dict[str, Any]:
    """The block of one version spec on ``ctx`` (exactly Tự tạo's ``integrate.evaluate``)."""
    from juli_backend.services.shopee_builder import specs as sp
    from juli_backend.services.shopee_builder.context import SpecRefused
    from juli_backend.services.shopee_builder.engine_families import integrate
    from juli_backend.services.shopee_recommendations.plan_aggregate import spec_start

    src = ctx.source_env or ctx.env
    spec_json = sp.as_json(spec)
    h = inputs_hash(spec_json, src, scope_items(card), src.as_of)
    start = spec_start(spec)
    try:
        done, targets = integrate.evaluate(ctx, spec, str(shop_id))
    except (SpecRefused, ValueError, KeyError, ArithmeticError) as exc:
        out = block_of(
            None,
            reason=f"refused:{type(exc).__name__}",
            start=start,
            targets=None,
            as_of=src.as_of,
            now=now,
            hash_=h,
        )
    else:
        reason = None
        if done.result is None:
            reason = done.refusal.code if done.refusal is not None else "refused"
        out = block_of(
            done.result,
            reason=reason,
            start=start,
            targets={t: e.result for t, e in targets},
            as_of=src.as_of,
            now=now,
            hash_=h,
        )
    out["_spec"] = spec_json
    return out


def no_spec_block(card: Mapping[str, Any], env: RecoEnv, now: datetime) -> dict[str, Any]:
    out = block_of(
        None,
        reason="no_spec",
        start=None,
        targets=None,
        as_of=env.as_of,
        now=now,
        hash_=inputs_hash(None, env, scope_items(card), env.as_of),
    )
    out["_spec"] = None
    return out


async def compute_many(
    session: AsyncSession,
    shop_id: uuid.UUID,
    env: RecoEnv,
    jobs: Sequence[Job],
    *,
    now: datetime,
    ctx: BuilderContext | None = None,
) -> list[dict[int, dict[str, Any]]]:
    """Per job: version number -> its block. ``ctx`` (the builder's own context, "Chọn") is used
    as it is; else one context is built for all jobs."""
    if not jobs:
        return []
    if ctx is None:
        ctx = await context_for(session, shop_id, env, jobs, now=now)
    else:
        _set_specs(jobs, now.date(), ctx.variations)
    src = ctx.source_env or ctx.env
    out: list[dict[int, dict[str, Any]]] = []
    for j in jobs:
        got: dict[int, dict[str, Any]] = {}
        for n in sorted({*j.specs, *j.no_spec}):
            if n in j.specs:
                got[n] = evaluate_spec(ctx, j.specs[n], shop_id, j.card, now=now)
                got[n]["spec_source"] = "rebuilt" if n in j.rebuilt else "stored"
            else:
                got[n] = no_spec_block(j.card, src, now)
        out.append(got)
    return out


def write_into(card: dict[str, Any], blocks: Mapping[int, Mapping[str, Any]]) -> dict[str, Any]:
    """Put the blocks on a card about to be saved (frozen with it): each version and the top."""
    vlist = card.get("versions")
    if vlist:
        for v in vlist:
            got = blocks.get(int(v.get("version") or 0))
            if got is not None:
                v[KEY] = dict(got)
                _lay_forecast(v, got)
                align_spend(v, got)
                align_voucher(v, got)
                if isinstance(v.get("metrics"), dict):  # the side-by-side reads the result too
                    v["metrics"].update(metrics_of_block(got))
    if blocks.get(1) is not None:
        card[KEY] = dict(blocks[1])
        _lay_forecast(card, blocks[1])
        align_spend(card, blocks[1])
        align_voucher(card, blocks[1])
    return card


def metrics_of_block(block: Mapping[str, Any]) -> dict[str, Any]:
    """A version's ``metrics`` figures from its result (own days; ``cost`` = Chi phí)."""
    own = block.get("own") or {}
    d = own.get("delta") or {}
    prof, gmv, orders = d.get("profit") or {}, d.get("gmv") or {}, d.get("orders") or {}
    return {
        "dprofit_p10": prof.get("p10"),
        "dprofit_p50": prof.get("p50"),
        "dprofit_p90": prof.get("p90"),
        "dgmv_p50": gmv.get("p50"),
        "dorders_p50": orders.get("p50"),
        "cost": block.get("cost_total"),
        "days": own.get("days"),
        "estimable": bool(block.get("estimable")),
    }


def rank_profit(block: Mapping[str, Any] | None) -> float | None:
    """The ranking's Δ lợi nhuận P50 (``rank_inputs.dprofit_p50``): the result's own-days P50."""
    return p50(block, "profit")


def rank_from_results(card: dict[str, Any]) -> None:
    """``rank_inputs.dprofit_p50`` of the card and each version = its stored result's P50 (the
    money layer's figure is kept as ``dprofit_p50_money`` for the record, never ranked on)."""

    def one(row: dict[str, Any], block: Mapping[str, Any] | None) -> None:
        ri = row.get("rank_inputs")
        if not isinstance(ri, dict) or block is None:
            return
        if "dprofit_p50_money" not in ri:
            ri["dprofit_p50_money"] = ri.get("dprofit_p50")
        ri["dprofit_p50"] = rank_profit(block)
        ri["dprofit_p50_basis"] = "result"

    for v in card.get("versions") or []:
        one(v, v.get(KEY))
    one(card, card.get(KEY))


# ---------------------------------------------------------------------------- persisting


async def _row(session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID) -> ActionCard | None:
    return await session.scalar(
        select(ActionCard).where(ActionCard.id == card_id, ActionCard.shop_id == shop_id)
    )


def break_even_roas_of(block: Mapping[str, Any] | None) -> float | None:
    """The break-even ROAS an ads card's stored result carries (``option.ads``), else None."""
    ads = ((block or {}).get("option") or {}).get("ads")
    value = ads.get("break_even_roas") if isinstance(ads, Mapping) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _is_ads_block(block: Mapping[str, Any] | None) -> bool:
    return isinstance(((block or {}).get("option") or {}).get("ads"), Mapping)


def note_history(meta: dict[str, Any], blocks: Mapping[int, Mapping[str, Any]]) -> None:
    """Append, per ads version, the engine version and break-even ROAS of a freshly computed
    block to ``meta['results_history']`` when either differs from the newest entry (so a refresh
    that changes nothing adds nothing, and an engine flip is one row). No figure shown changes."""
    history = dict(meta.get(META_HISTORY) or {})
    for n, b in blocks.items():
        if not _is_ads_block(b):
            continue
        entry = {
            "engine_version": b.get("engine_version"),
            "break_even_roas": break_even_roas_of(b),
            "computed_at": b.get("computed_at"),
            "inputs_hash": b.get("inputs_hash"),
        }
        rows = list(history.get(str(n)) or [])
        last = rows[-1] if rows else None
        if (
            last is not None
            and last.get("engine_version") == entry["engine_version"]
            and last.get("break_even_roas") == entry["break_even_roas"]
        ):
            continue
        history[str(n)] = [*rows, entry][-HISTORY_KEEP:]
    if history:
        meta[META_HISTORY] = history


def history_of(meta: Mapping[str, Any] | None, version: int | None = None) -> list[dict[str, Any]]:
    """The recorded break-even ROAS history of a card (oldest first): all versions, or one."""
    stored = (meta or {}).get(META_HISTORY) or {}
    out: list[dict[str, Any]] = []
    for n in sorted(stored, key=lambda k: int(k)):
        if version is None or int(n) == version:
            out.extend({**e, "version": int(n)} for e in stored[n])
    return out


async def card_history(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID, version: int | None = None
) -> list[dict[str, Any]]:
    """:func:`history_of` for one stored card (empty when the card is missing)."""
    row = await _row(session, shop_id, card_id)
    if row is None:
        return []
    return history_of(json.loads(row.metadata_json or "{}"), version)


async def save(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    card: Mapping[str, Any],
    blocks: Mapping[int, Mapping[str, Any]],
    *,
    status: str | None,
    chosen_version: int | None = None,
) -> bool:
    """Store recomputed blocks in the card's metadata (the event stays as it was frozen). An
    approved / executed card first keeps the result it was approved with (once)."""
    row = await _row(session, shop_id, card_id)
    if row is None:
        return False
    meta = json.loads(row.metadata_json or "{}")
    if status in APPROVED_LIKE and not meta.get(AT_APPROVAL):
        n = chosen_version or meta.get("chosen_version") or 1
        before = version_result(card, int(n))
        if before is None:
            before = dict(blocks.get(int(n)) or {}) or None
        if before is not None:
            meta[AT_APPROVAL] = {**before, "version": int(n)}
    results = dict(meta.get(META_RESULTS) or {})
    for n, b in blocks.items():
        results[str(n)] = dict(b)
    meta[META_RESULTS] = results
    note_history(meta, blocks)
    first = results.get("1")
    if isinstance(first, Mapping) and "estimable" in first:
        # the product queue reads it (``product_queue.estimated_of``): no estimate queues behind
        meta["estimated"] = bool(first["estimable"])
    row.metadata_json = json.dumps(meta, default=str)
    await decisions.writer.follow_meta(session, row.shop_id, row.id, meta)
    return True


async def freeze_at_approval(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    card: Mapping[str, Any],
    version: int,
) -> None:
    """At approval: keep the chosen version's result as ``result_at_approval`` (first time only)."""
    row = await _row(session, shop_id, card_id)
    block = version_result(card, version)
    if row is None or block is None:
        return
    meta = json.loads(row.metadata_json or "{}")
    if meta.get(AT_APPROVAL):
        return
    meta[AT_APPROVAL] = {**block, "version": int(version)}
    row.metadata_json = json.dumps(meta, default=str)
    await decisions.writer.follow_meta(session, row.shop_id, row.id, meta)


@dataclass
class Counts:
    cards: int = 0
    updated: int = 0
    fresh: int = 0
    not_estimable: int = 0
    failed: int = 0
    #: per failed card, its exception type (a reason code, never a value)
    failed_reasons: dict[str, int] = field(default_factory=dict)

    def json(self) -> dict[str, int]:
        return {
            "cards": self.cards,
            "updated": self.updated,
            "fresh": self.fresh,
            "not_estimable": self.not_estimable,
            "failed": self.failed,
        }


async def refresh_shop(
    session: AsyncSession,
    shop_id: uuid.UUID,
    env: RecoEnv,
    *,
    now: datetime,
    force: bool = False,
    dry_run: bool = False,
    card_ids: Sequence[uuid.UUID] | None = None,
) -> Counts:
    """Recompute and store the result of every non-terminal card (approved, executed and
    measuring ones too) whose stored result is missing or stale on ``env`` -- every one with
    ``force``. Idempotent: a second run finds every result fresh and writes nothing."""
    from juli_backend.services.shopee_recommendations import store

    counts = Counts()
    stmt = (
        select(ShopProposal)
        .join(ActionCard, ActionCard.id == ShopProposal.id)
        .where(
            ShopProposal.shop_id == shop_id,
            ActionCard.status == store.CARD_STATUS,
            ShopProposal.status.in_(list(NON_TERMINAL)),
        )
        .order_by(ShopProposal.created_at)
    )
    if card_ids is not None:
        stmt = stmt.where(ShopProposal.id.in_(list(card_ids)))
    proposals = list((await session.scalars(stmt)).all())
    todo: list[tuple[ShopProposal, dict[str, Any]]] = []
    for p in proposals:
        card = await store.card_payload(session, shop_id, p.id)
        if card is None:
            continue
        counts.cards += 1
        live = _version_numbers(card, None)
        same_day = p.status == STATUS_PLANNED  # C3: a card in a plan is re-based daily
        if not force and all(
            is_fresh(version_result(card, n), env, card, same_day=same_day) for n in live
        ):
            counts.fresh += 1
            continue
        todo.append((p, card))
    for p, card in todo:
        pid = p.id  # read before the savepoint: a rollback expires ``p``
        # one card, one SAVEPOINT: a card that fails is rolled back alone, counted and logged
        # (type / step / frames, never values); the shop's other cards and its commit go on
        try:
            async with session.begin_nested():
                outcome = await _refresh_one_result(
                    session, shop_id, env, p, card, now=now, dry_run=dry_run
                )
        except Exception as exc:
            counts.failed += 1
            reason = type(exc).__name__
            counts.failed_reasons[reason] = counts.failed_reasons.get(reason, 0) + 1
            logger.warning(
                "shopee_reco_result_card_failed card=%s step=compute_result %s",
                pid,
                describe(exc),
                extra={"shop_id": str(shop_id), "card_id": str(pid)},
            )
            continue
        if outcome.not_estimable:
            counts.not_estimable += 1
        if outcome.updated:
            counts.updated += 1
    if not dry_run:
        await session.flush()
    return counts


#: frozen results patched per run (a budget: the rest wait for the next daily run)
REBASE_PER_RUN = 25


async def rebase_frozen(
    session: AsyncSession, shop_id: uuid.UUID, *, limit: int = REBASE_PER_RUN
) -> int:
    """Give a result frozen at approval before owner #291 its ``core.campaign_spend`` (the whole
    expected campaign spend Đo lường compares the real spend with; older ones only have the
    cost). Only that figure is taken, from the card's current stored result of the same version:
    the forecast the card was approved with stays as it was. Picks only frozen results that lack
    the key and whose current result has a value for it, so a second run finds nothing and
    writes nothing; at most ``limit`` cards per run. A card whose change set is closed (done or cut:
    the card reads as measured, though its proposal stays ``executed``) is skipped, so a closed
    verdict keeps its frozen expected spend (owner #307). Never raises (a card it cannot read is
    skipped and logged by type). Returns the cards written."""
    from juli_backend.services.shopee_recommendations import service, store

    stmt = (
        select(ActionCard)
        .join(ShopProposal, ShopProposal.id == ActionCard.id)
        .where(
            ShopProposal.shop_id == shop_id,
            ActionCard.shop_id == shop_id,
            ActionCard.status == store.CARD_STATUS,
            ShopProposal.status.in_(list(APPROVED_LIKE)),
        )
        .order_by(ShopProposal.created_at)
    )
    written = 0
    try:
        rows = list((await session.scalars(stmt)).all())
    except Exception as exc:
        logger.warning("shopee_reco_rebase_frozen_failed %s", describe(exc))
        return 0
    # a card with a closed change set keeps its verdict: the proposal status never turns
    # ``measured``, so the closed window (the same read as the board) is the test
    try:
        closed = {
            cid
            for cid, state in (
                await service.measurement_states(session, shop_id, [r.id for r in rows])
            ).items()
            if state.get("window_closed")
        }
    except Exception as exc:
        logger.warning("shopee_reco_rebase_frozen_failed %s", describe(exc))
        return 0
    for row in rows:
        if written >= limit:
            break
        if str(row.id) in closed:
            continue
        try:
            meta = json.loads(row.metadata_json or "{}")
            frozen = meta.get(AT_APPROVAL)
            core = frozen.get("core") if isinstance(frozen, dict) else None
            if not isinstance(core, dict) or "campaign_spend" in core:
                continue
            now_block = (meta.get(META_RESULTS) or {}).get(str(frozen.get("version") or 1))
            now_core = now_block.get("core") if isinstance(now_block, dict) else None
            whole = now_core.get("campaign_spend") if isinstance(now_core, dict) else None
            if whole is None:
                continue
            core["campaign_spend"] = whole
            row.metadata_json = json.dumps(meta, default=str)
            await decisions.writer.follow_meta(session, row.shop_id, row.id, meta)
            written += 1
        except (ValueError, TypeError, AttributeError) as exc:
            logger.warning("shopee_reco_rebase_frozen_card_skipped %s", describe(exc))
    if written:
        await session.flush()
    return written


@dataclass(frozen=True)
class _CardOutcome:
    updated: bool
    not_estimable: bool


async def _refresh_one_result(
    session: AsyncSession,
    shop_id: uuid.UUID,
    env: RecoEnv,
    p: ShopProposal,
    card: dict[str, Any],
    *,
    now: datetime,
    dry_run: bool,
) -> _CardOutcome:
    """One card's result: compute it and (unless ``dry_run``) store it."""
    from juli_backend.services.shopee_recommendations import store

    [blocks] = await compute_many(session, shop_id, env, [Job(card)], now=now)
    meta = await store.card_meta(session, shop_id, p.id)
    chosen = int(meta.get("chosen_version") or 1)
    head = blocks.get(chosen) or blocks.get(1)
    not_estimable = head is None or not head.get("estimable")
    if dry_run:
        return _CardOutcome(True, not_estimable)
    saved = await save(session, shop_id, p.id, card, blocks, status=p.status, chosen_version=chosen)
    return _CardOutcome(bool(saved), not_estimable)


__all__ = [
    "AT_APPROVAL",
    "KEY",
    "NON_TERMINAL",
    "Counts",
    "Job",
    "apply",
    "block_of",
    "compute_many",
    "core_of",
    "freeze_at_approval",
    "is_fresh",
    "measured_block",
    "metric_band",
    "profit_band",
    "option_of",
    "p50",
    "per_day",
    "rebase_frozen",
    "align_voucher",
    "rank_from_results",
    "rank_profit",
    "refresh_shop",
    "save",
    "summary",
    "version_result",
    "write_into",
]
