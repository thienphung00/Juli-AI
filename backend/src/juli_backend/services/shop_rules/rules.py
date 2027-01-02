"""The per-shop rule store (fast track P8-C, ADR-109 d.12).

Everything in the video's "Quy tắc do bạn đặt" is set by the seller (or, in the
operator phase, by the Juli team on the seller's behalf), never chosen by Juli.
Each value is one ``shop_rules`` row with ``set_by`` ('team' | 'seller'),
``set_by_user_id`` and ``set_at``.

- ``stability_band`` (scope: metric key) -- ± %, 0 < v ≤ 100. Unset: no day-7
  question for that metric.
- ``product_cost`` (scope: TikTok product id) -- VND per unit, ≥ 0. Unset:
  revenue ranking.
- ``min_margin_pct`` (shop-wide) -- %, 0 ≤ v < 100. Unset: no price
  recommendation.
- ``max_discount_pct`` (scope: TikTok SKU id) -- %, 0 ≤ v ≤ 100. Unset: no price
  recommendation.
- ``max_open_cards`` (shop-wide) -- int 5..30. Unset: 30 (D24.21 (2); was
  1..5, unset 5 -- a stored value below 5 reads as 5).
- ``auto_levers`` (shop-wide) -- subset of title / description / attributes /
  image. Unset: all four.
- ``protected_terms`` (shop-wide) -- list of non-empty strings. Unset: none.

Price is never an auto-executable lever (D13): ``"price"`` is rejected.

Fast track P14-F (contract ``fasttrack/contracts/p14-rules-and-cost.md``):
what no TikTok API gives Juli, each optional --

- ``sku_cost`` (scope: TikTok SKU id) -- VND per unit, ≥ 0. Wins over
  ``product_cost`` for that SKU.
- ``default_gross_margin_pct`` (shop-wide) -- %, 0 < v < 100: the margin to
  assume for a product with no cost set.
- ``default_max_discount_pct`` (shop-wide) -- %, 0 ≤ v ≤ 100: the discount cap
  for every SKU without its own ``max_discount_pct``.
- ``program_fee_pct`` (shop-wide) -- %, 0 ≤ v < 100: the fee of the programmes
  the shop is in (Voucher Xtra, Flash Sale service fee …), known only after an
  order settles.
- ``joins_platform_campaigns`` (shop-wide) -- bool.
- ``platform_campaign_note`` (shop-wide) -- text ≤ 500: the campaigns the
  seller has registered for (there is no campaign-registration API).
- ``target_roas`` (shop-wide) -- 0 < v ≤ 100 (GMV ÷ ad cost).
- ``gmv_max_daily_budget`` (shop-wide) -- VND per day, ≥ 0 (no Business API yet).
- ``live_schedule`` (shop-wide) -- up to 14 regular LIVE slots
  ``{"days": ["mon", …], "start": "HH:MM", "end": "HH:MM"}``.

Fast track D24.21 (5), the content runs' voice (``content_cards.driver``):

- ``content_tone`` (shop-wide) -- "Giọng văn", free text ≤ 300 characters.
- ``banned_terms`` (shop-wide) -- "Từ không được dùng", ≤ 50 terms of ≤ 100
  characters. Content drafts must not contain them, and neither may a listing
  title / description Juli writes (``listing_edits``).

P90 step 4 (Cài đặt › Thông số shop, ADR-120 d.12): what the seller imports from the
template, keyed per SKU (scope ``item_id`` or ``item_id:variation_id``, see
``services/shop_inputs.sku_scope``) or per month (scope ``YYYY-MM``) --

- ``packaging_cost`` (scope: SKU) -- VND per order line, ≥ 0.
- ``stock`` (scope: SKU) -- units, integer ≥ 0.
- ``restock_date`` (scope: SKU) -- ISO date ``YYYY-MM-DD``.
- ``product_group`` (scope: SKU) -- ``thuong_hieu`` | ``phan_phoi``.
- ``item_status`` (scope: SKU) -- ``ban`` | ``tam_dung`` | ``ngung`` | ``xa_hang``.
- ``kol_sample`` (scope: ``kol:<kol_key>:<SKU scope>``) -- P91 D-9, the Mẫu KOL sheet: the samples
  sent to one KOL for one product, a list of ``{handle, qty, sent_on, ship_fee}`` (qty > 0,
  ``sent_on`` an ISO date, ``ship_fee`` VND >= 0); an empty list = none sent.

P91 D-12 (pack, bill of materials and the seller's own VAT):

- ``pack_count`` (scope: SKU / variation) -- single items in one sold unit, integer 1..100
  ("Combo 3 hộp" = 3). A SKU's giá vốn is the cost of ONE item.
- ``pack_components`` (scope: listing / variation without a SKU of its own) -- the bill of
  materials, a list of ``{"sku": component SKU, "qty": n}``, at most 20 lines.
- ``vat_rate`` (scope: SKU) -- 0, 5, 8 or 10 (%).

P92 B-1 (Cài đặt › Loại trừ sản phẩm):

- ``excluded`` (scope: item id) -- true: the listing gets no cards, no product rows, no builder
  entry and no Phân tích flags; its sales stay in the shop totals.
- ``exclude_reason`` (scope: item id) -- ``ngung_ban`` | ``qua_tang`` | ``phan_phoi`` | ``khac``.
- ``prices_include_vat`` / ``cost_includes_vat`` (shop-wide) -- true / false. Unset until the
  seller says (the profit is then shown before VAT).

- ``monthly_gmv_target`` / ``monthly_orders_target`` / ``monthly_aov_target`` /
  ``monthly_margin_target`` / ``daily_marketing_cap`` (scope: month) -- the month's
  targets and the daily marketing cap.

The P14-F keys are read by nothing yet but the ranking layer's typed accessor
(``economics.shop_economics``).

Wired today: ``max_open_cards`` caps Optimize Product's surfaced cards
(``action_cards.persist``), ``auto_levers`` decides which cards are executable
(the decisions list and approve), ``stability_band`` drives the day-7
guardrail, ``protected_terms`` gate the seller's edit at the consent step
(``listing_edits``, P10-A). The cost, margin and discount rules are stored for
the ranking / price consumers that do not exist yet.
"""

from __future__ import annotations

import csv
import io
import json
import re
import uuid
from collections.abc import Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from sqlalchemy import ScalarSelect, delete, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.run_changes import SET_BY_VALUES, ShopRule

STABILITY_BAND = "stability_band"
PRODUCT_COST = "product_cost"
MIN_MARGIN_PCT = "min_margin_pct"
MAX_DISCOUNT_PCT = "max_discount_pct"
MAX_OPEN_CARDS = "max_open_cards"
AUTO_LEVERS = "auto_levers"
PROTECTED_TERMS = "protected_terms"
# P14-F: what the APIs cannot tell Juli.
SKU_COST = "sku_cost"
DEFAULT_GROSS_MARGIN_PCT = "default_gross_margin_pct"
DEFAULT_MAX_DISCOUNT_PCT = "default_max_discount_pct"
PROGRAM_FEE_PCT = "program_fee_pct"
JOINS_PLATFORM_CAMPAIGNS = "joins_platform_campaigns"
PLATFORM_CAMPAIGN_NOTE = "platform_campaign_note"
TARGET_ROAS = "target_roas"
GMV_MAX_DAILY_BUDGET = "gmv_max_daily_budget"
LIVE_SCHEDULE = "live_schedule"
# D24.21 (5): the content runs' voice.
CONTENT_TONE = "content_tone"
BANNED_TERMS = "banned_terms"
#: ETL-B7: the bottleneck engine's window in days (shop-wide), 7 until the seller sets it.
ENGINE_WINDOW = "engine_window"
ENGINE_WINDOWS: tuple[int, ...] = (7, 30, 90)
DEFAULT_ENGINE_WINDOW = 7

# P90 step 4: the seller import's SKU and monthly keys.
PACKAGING = "packaging_cost"
STOCK = "stock"
RESTOCK_DATE = "restock_date"
PRODUCT_GROUP = "product_group"
ITEM_STATUS = "item_status"
KOL_SAMPLE = "kol_sample"
# P91 D-12: pack multiplier, bill of materials, the seller's own VAT.
PACK_COUNT = "pack_count"
PACK_COMPONENTS = "pack_components"
VAT_RATE = "vat_rate"
#: Owner 2026-11-19: the shop-wide VAT rate used for a SKU with no ``vat_rate`` of its own.
VAT_RATE_DEFAULT = "vat_rate_default"
# P92 B-1: a listing the shop leaves out of cards, product lists and the builder (its sales stay in
# the shop totals). Both keys are scoped to the item id.
EXCLUDED = "excluded"
EXCLUDE_REASON = "exclude_reason"
PRICES_INCLUDE_VAT = "prices_include_vat"
COST_INCLUDES_VAT = "cost_includes_vat"
MONTHLY_GMV = "monthly_gmv_target"
MONTHLY_ORDERS = "monthly_orders_target"
MONTHLY_AOV = "monthly_aov_target"
MONTHLY_MARGIN_PCT = "monthly_margin_target"
MONTHLY_MARKETING_CAP = "daily_marketing_cap"

PRODUCT_GROUPS: tuple[str, ...] = ("thuong_hieu", "phan_phoi")
#: P92 B-1 reasons: ngừng bán · quà tặng · hàng phân phối · khác.
EXCLUDE_REASONS: tuple[str, ...] = ("ngung_ban", "qua_tang", "phan_phoi", "khac")
ITEM_STATUSES: tuple[str, ...] = ("ban", "tam_dung", "ngung", "xa_hang")
#: Per-SKU keys the import writes (``sku_cost`` and ``max_discount_pct`` are the older ones).
SKU_INPUT_RULE_KEYS: tuple[str, ...] = (
    SKU_COST,
    PACKAGING,
    MAX_DISCOUNT_PCT,
    STOCK,
    RESTOCK_DATE,
    PRODUCT_GROUP,
    ITEM_STATUS,
    PACK_COUNT,
    PACK_COMPONENTS,
    VAT_RATE,
    EXCLUDED,
    EXCLUDE_REASON,
)
#: Shop-wide VAT flags the seller import writes (true / false; absent = not stated).
VAT_FLAG_RULE_KEYS: tuple[str, ...] = (PRICES_INCLUDE_VAT, COST_INCLUDES_VAT)
#: Per-month keys the import writes, in the template's column order.
MONTHLY_RULE_KEYS: tuple[str, ...] = (
    MONTHLY_GMV,
    MONTHLY_ORDERS,
    MONTHLY_AOV,
    MONTHLY_MARGIN_PCT,
    MONTHLY_MARKETING_CAP,
)
MONTH_SCOPE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
KOL_SAMPLE_SCOPE = re.compile(r"^kol:a[0-9a-f]{12}:[^\s:]{1,64}(:[^\s:]{1,32})?$")
MAX_KOL_SAMPLES = 200
MAX_SAMPLE_QTY = 10_000
MAX_VND_VALUE = 10_000_000_000_000
MAX_STOCK = 10_000_000
MAX_PACK_COUNT = 100
MAX_COMPONENTS = 20
MAX_COMPONENT_QTY = 1000
VAT_RATES_PCT: tuple[int, ...] = (0, 5, 8, 10)

#: The P14-F keys, in the editor's order.
OFF_API_RULE_KEYS: tuple[str, ...] = (
    SKU_COST,
    DEFAULT_GROSS_MARGIN_PCT,
    DEFAULT_MAX_DISCOUNT_PCT,
    PROGRAM_FEE_PCT,
    JOINS_PLATFORM_CAMPAIGNS,
    PLATFORM_CAMPAIGN_NOTE,
    TARGET_ROAS,
    GMV_MAX_DAILY_BUDGET,
    LIVE_SCHEDULE,
)

RULE_KEYS: tuple[str, ...] = (
    STABILITY_BAND,
    PRODUCT_COST,
    MIN_MARGIN_PCT,
    MAX_DISCOUNT_PCT,
    MAX_OPEN_CARDS,
    AUTO_LEVERS,
    PROTECTED_TERMS,
    CONTENT_TONE,
    BANNED_TERMS,
    ENGINE_WINDOW,
    *OFF_API_RULE_KEYS,
    PACKAGING,
    STOCK,
    RESTOCK_DATE,
    PRODUCT_GROUP,
    ITEM_STATUS,
    PACK_COUNT,
    PACK_COMPONENTS,
    VAT_RATE,
    EXCLUDED,
    EXCLUDE_REASON,
    *VAT_FLAG_RULE_KEYS,
    VAT_RATE_DEFAULT,
    *MONTHLY_RULE_KEYS,
    KOL_SAMPLE,
)

#: P14-F shop-wide keys; each is a ``ShopRules`` attribute of the same name.
_SHOP_WIDE_OFF_API: frozenset[str] = frozenset(set(OFF_API_RULE_KEYS) - {SKU_COST})

#: Rules keyed by a subject (metric / product / SKU); the rest are shop-wide.
SCOPED_RULES: frozenset[str] = frozenset(
    {
        STABILITY_BAND,
        PRODUCT_COST,
        MAX_DISCOUNT_PCT,
        SKU_COST,
        PACKAGING,
        STOCK,
        RESTOCK_DATE,
        PRODUCT_GROUP,
        ITEM_STATUS,
        KOL_SAMPLE,
        PACK_COUNT,
        PACK_COMPONENTS,
        VAT_RATE,
        EXCLUDED,
        EXCLUDE_REASON,
        *MONTHLY_RULE_KEYS,
    }
)

WEEKDAYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MAX_LIVE_SLOTS = 14
MAX_NOTE_LENGTH = 500
MAX_TARGET_ROAS = 100
MAX_DAILY_BUDGET_VND = 10_000_000_000

#: The metric keys a stability band can be set for -- the impact reader's
#: metrics (``services/impact/metric_map.ALL_METRICS``): Lượt hiển thị,
#: CTR, tỷ lệ chuyển đổi, số sản phẩm bán, GMV, đơn hàng SKU, AOV.
BAND_METRICS: tuple[str, ...] = (
    "impressions",
    "ctr",
    "conversion_rate",
    "items_sold",
    "gmv",
    "sku_orders",
    "gmv_per_order",
)

LISTING_LEVERS: tuple[str, ...] = ("title", "description", "attributes", "image")
DEFAULT_AUTO_LEVERS: frozenset[str] = frozenset(LISTING_LEVERS)
#: D24.21 (2): "Số thẻ mở cùng lúc" is 5..30, 30 until set (the D24.17 open limit).
DEFAULT_MAX_OPEN_CARDS = 30
MIN_OPEN_CARDS_FLOOR = 5
MAX_OPEN_CARDS_CEILING = 30
MAX_PROTECTED_TERMS = 200
MAX_TERM_LENGTH = 100
#: D24.21 (5).
MAX_TONE_LENGTH = 300
MAX_BANNED_TERMS = 50


class RuleValidationError(ValueError):
    """A rule write the store refuses; the message is safe to show the caller."""


@dataclass(frozen=True)
class RuleValue:
    value: Any
    set_by: str | None
    set_by_user_id: uuid.UUID | None
    set_at: datetime | None


@dataclass
class ShopRules:
    """All of a shop's rules, defaults applied where nothing is set."""

    stability_band: dict[str, RuleValue] = field(default_factory=dict)
    product_cost: dict[str, RuleValue] = field(default_factory=dict)
    max_discount_pct: dict[str, RuleValue] = field(default_factory=dict)
    min_margin_pct: RuleValue | None = None
    max_open_cards: RuleValue = field(
        default_factory=lambda: RuleValue(DEFAULT_MAX_OPEN_CARDS, None, None, None)
    )
    auto_levers: RuleValue = field(
        default_factory=lambda: RuleValue(sorted(DEFAULT_AUTO_LEVERS), None, None, None)
    )
    protected_terms: RuleValue = field(default_factory=lambda: RuleValue([], None, None, None))
    # D24.21 (5): unset until the seller sets them.
    content_tone: RuleValue | None = None
    banned_terms: RuleValue = field(default_factory=lambda: RuleValue([], None, None, None))
    engine_window: RuleValue = field(
        default_factory=lambda: RuleValue(DEFAULT_ENGINE_WINDOW, None, None, None)
    )
    # P14-F: unset (``None`` / empty) until the seller sets them.
    sku_cost: dict[str, RuleValue] = field(default_factory=dict)
    default_gross_margin_pct: RuleValue | None = None
    default_max_discount_pct: RuleValue | None = None
    program_fee_pct: RuleValue | None = None
    joins_platform_campaigns: RuleValue | None = None
    platform_campaign_note: RuleValue | None = None
    target_roas: RuleValue | None = None
    gmv_max_daily_budget: RuleValue | None = None
    live_schedule: RuleValue | None = None


def _number(value: Any, *, rule: str) -> Decimal:
    if isinstance(value, bool):
        raise RuleValidationError(f"{rule}: value must be a number")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise RuleValidationError(f"{rule}: value must be a number") from None
    if not number.is_finite():
        raise RuleValidationError(f"{rule}: value must be a finite number")
    return number


def _json_number(number: Decimal) -> int | float:
    return int(number) if number == number.to_integral_value() else float(number)


def validate_rule(rule_key: str, scope_ref: str, value: Any) -> tuple[str, Any]:
    """Normalise ``(scope_ref, value)`` for ``rule_key`` or raise ``RuleValidationError``."""
    if rule_key not in RULE_KEYS:
        raise RuleValidationError(f"unknown rule {rule_key!r}; known rules: {list(RULE_KEYS)}")
    scope_ref = (scope_ref or "").strip()
    if rule_key in SCOPED_RULES:
        if not scope_ref:
            raise RuleValidationError(f"{rule_key}: scope_ref is required")
        if len(scope_ref) > 100:
            raise RuleValidationError(f"{rule_key}: scope_ref is too long")
    elif scope_ref:
        raise RuleValidationError(f"{rule_key}: a shop-wide rule takes no scope_ref")

    if rule_key in _SELLER_INPUT_VALIDATORS:
        if rule_key in MONTHLY_RULE_KEYS and not MONTH_SCOPE.match(scope_ref):
            raise RuleValidationError(f"{rule_key}: scope_ref is a month, YYYY-MM")
        if rule_key == KOL_SAMPLE and not KOL_SAMPLE_SCOPE.match(scope_ref):
            raise RuleValidationError(f"{rule_key}: scope_ref is kol:<kol_key>:<SKU scope>")
        return scope_ref, _SELLER_INPUT_VALIDATORS[rule_key](value)
    if rule_key == STABILITY_BAND:
        if scope_ref not in BAND_METRICS:
            raise RuleValidationError(
                f"stability_band: unknown metric {scope_ref!r}; known: {list(BAND_METRICS)}"
            )
        band = _number(value, rule=rule_key)
        if not Decimal(0) < band <= Decimal(100):
            raise RuleValidationError("stability_band: value must be > 0 and ≤ 100 (%)")
        return scope_ref, _json_number(band)
    if rule_key in (PRODUCT_COST, SKU_COST):
        cost = _number(value, rule=rule_key)
        if cost < 0:
            raise RuleValidationError(f"{rule_key}: value must be ≥ 0")
        return scope_ref, _json_number(cost)
    if rule_key in _OFF_API_VALIDATORS:
        return scope_ref, _OFF_API_VALIDATORS[rule_key](value)
    if rule_key in (MIN_MARGIN_PCT, MAX_DISCOUNT_PCT):
        pct = _number(value, rule=rule_key)
        upper_ok = pct < 100 if rule_key == MIN_MARGIN_PCT else pct <= 100
        if pct < 0 or not upper_ok:
            raise RuleValidationError(f"{rule_key}: value is a percentage out of range")
        return scope_ref, _json_number(pct)
    if rule_key == MAX_OPEN_CARDS:
        if isinstance(value, bool) or not isinstance(value, int):
            raise RuleValidationError("max_open_cards: value must be an integer")
        if not MIN_OPEN_CARDS_FLOOR <= value <= MAX_OPEN_CARDS_CEILING:
            raise RuleValidationError(
                f"max_open_cards: value must be between {MIN_OPEN_CARDS_FLOOR} "
                f"and {MAX_OPEN_CARDS_CEILING}"
            )
        return scope_ref, value
    if rule_key == ENGINE_WINDOW:
        if isinstance(value, bool) or not isinstance(value, int) or value not in ENGINE_WINDOWS:
            raise RuleValidationError(f"engine_window: value must be one of {list(ENGINE_WINDOWS)}")
        return scope_ref, value
    if rule_key == CONTENT_TONE:
        if not isinstance(value, str) or not value.strip():
            raise RuleValidationError("content_tone: value must be non-empty text")
        tone = value.strip()
        if len(tone) > MAX_TONE_LENGTH:
            raise RuleValidationError(f"content_tone: at most {MAX_TONE_LENGTH} characters")
        return scope_ref, tone
    if rule_key == BANNED_TERMS:
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise RuleValidationError("banned_terms: value must be a list of strings")
        banned = list(dict.fromkeys(term.strip() for term in value if term.strip()))
        if len(banned) > MAX_BANNED_TERMS:
            raise RuleValidationError(f"banned_terms: at most {MAX_BANNED_TERMS} terms")
        if any(len(t) > MAX_TERM_LENGTH for t in banned):
            raise RuleValidationError(
                f"banned_terms: each term is at most {MAX_TERM_LENGTH} characters"
            )
        return scope_ref, banned
    if rule_key == AUTO_LEVERS:
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise RuleValidationError("auto_levers: value must be a list of lever names")
        if "price" in value:
            raise RuleValidationError("auto_levers: price is never auto-executable (D13)")
        unknown = sorted(set(value) - set(LISTING_LEVERS))
        if unknown:
            raise RuleValidationError(
                f"auto_levers: unknown levers {unknown}; known: {list(LISTING_LEVERS)}"
            )
        return scope_ref, sorted(set(value))
    # PROTECTED_TERMS
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise RuleValidationError("protected_terms: value must be a list of strings")
    terms = [term.strip() for term in value if term.strip()]
    if len(terms) > MAX_PROTECTED_TERMS or any(len(t) > MAX_TERM_LENGTH for t in terms):
        raise RuleValidationError("protected_terms: too many terms, or a term is too long")
    return scope_ref, list(dict.fromkeys(terms))


def _pct(value: Any, *, rule: str, low_open: bool, high: int, high_open: bool) -> int | float:
    pct = _number(value, rule=rule)
    low_ok = pct > 0 if low_open else pct >= 0
    high_ok = pct < high if high_open else pct <= high
    if not (low_ok and high_ok):
        raise RuleValidationError(f"{rule}: value is a percentage out of range")
    return _json_number(pct)


def _bool(value: Any, *, rule: str) -> bool:
    if not isinstance(value, bool):
        raise RuleValidationError(f"{rule}: value must be true or false")
    return value


def _note(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuleValidationError(f"{PLATFORM_CAMPAIGN_NOTE}: value must be non-empty text")
    text = value.strip()
    if len(text) > MAX_NOTE_LENGTH:
        raise RuleValidationError(f"{PLATFORM_CAMPAIGN_NOTE}: at most {MAX_NOTE_LENGTH} characters")
    return text


def _target_roas(value: Any) -> int | float:
    roas = _number(value, rule=TARGET_ROAS)
    if not Decimal(0) < roas <= Decimal(MAX_TARGET_ROAS):
        raise RuleValidationError(f"{TARGET_ROAS}: value must be > 0 and ≤ {MAX_TARGET_ROAS}")
    return _json_number(roas)


def _daily_budget(value: Any) -> int | float:
    budget = _number(value, rule=GMV_MAX_DAILY_BUDGET)
    if not Decimal(0) <= budget <= Decimal(MAX_DAILY_BUDGET_VND):
        raise RuleValidationError(f"{GMV_MAX_DAILY_BUDGET}: value must be ≥ 0 VND per day")
    return _json_number(budget)


def _clock(value: Any, *, rule: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    parts = text.split(":")
    if len(parts) != 2 or not all(p.isdigit() and len(p) == 2 for p in parts):
        raise RuleValidationError(f"{rule}: times are HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59:
        raise RuleValidationError(f"{rule}: times are HH:MM")
    return f"{hour:02d}:{minute:02d}"


def _live_schedule(value: Any) -> list[dict[str, Any]]:
    rule = LIVE_SCHEDULE
    if not isinstance(value, list):
        raise RuleValidationError(f"{rule}: value must be a list of slots")
    if len(value) > MAX_LIVE_SLOTS:
        raise RuleValidationError(f"{rule}: at most {MAX_LIVE_SLOTS} slots")
    slots: list[dict[str, Any]] = []
    for slot in value:
        if not isinstance(slot, Mapping) or set(slot) != {"days", "start", "end"}:
            raise RuleValidationError(f"{rule}: each slot is {{days, start, end}}")
        days = slot["days"]
        if (
            not isinstance(days, list)
            or not days
            or not all(isinstance(d, str) and d in WEEKDAYS for d in days)
        ):
            raise RuleValidationError(f"{rule}: days are a non-empty subset of {list(WEEKDAYS)}")
        start, end = _clock(slot["start"], rule=rule), _clock(slot["end"], rule=rule)
        if start == end:
            raise RuleValidationError(f"{rule}: a slot cannot start and end at the same time")
        ordered = [d for d in WEEKDAYS if d in set(days)]
        normalised = {"days": ordered, "start": start, "end": end}
        if normalised not in slots:
            slots.append(normalised)
    return slots


#: P14-F validators (``sku_cost`` shares ``product_cost``'s rule above).
_OFF_API_VALIDATORS: Mapping[str, Any] = {
    DEFAULT_GROSS_MARGIN_PCT: lambda v: _pct(
        v, rule=DEFAULT_GROSS_MARGIN_PCT, low_open=True, high=100, high_open=True
    ),
    DEFAULT_MAX_DISCOUNT_PCT: lambda v: _pct(
        v, rule=DEFAULT_MAX_DISCOUNT_PCT, low_open=False, high=100, high_open=False
    ),
    PROGRAM_FEE_PCT: lambda v: _pct(
        v, rule=PROGRAM_FEE_PCT, low_open=False, high=100, high_open=True
    ),
    JOINS_PLATFORM_CAMPAIGNS: lambda v: _bool(v, rule=JOINS_PLATFORM_CAMPAIGNS),
    PLATFORM_CAMPAIGN_NOTE: _note,
    TARGET_ROAS: _target_roas,
    GMV_MAX_DAILY_BUDGET: _daily_budget,
    LIVE_SCHEDULE: _live_schedule,
}


def _non_negative(value: Any, *, rule: str, ceiling: int = MAX_VND_VALUE) -> int | float:
    number = _number(value, rule=rule)
    if not Decimal(0) <= number <= Decimal(ceiling):
        raise RuleValidationError(f"{rule}: value must be between 0 and {ceiling}")
    return _json_number(number)


def _count(value: Any, *, rule: str, ceiling: int) -> int:
    number = _number(value, rule=rule)
    if number != number.to_integral_value() or not Decimal(0) <= number <= Decimal(ceiling):
        raise RuleValidationError(f"{rule}: value must be a whole number between 0 and {ceiling}")
    return int(number)


def _count_between(value: Any, *, rule: str, low: int, high: int) -> int:
    number = _number(value, rule=rule)
    if number != number.to_integral_value() or not Decimal(low) <= number <= Decimal(high):
        raise RuleValidationError(f"{rule}: value must be a whole number from {low} to {high}")
    return int(number)


def _iso_date(value: Any) -> str:
    try:
        parsed = date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        parsed = None
    if parsed is None or parsed.isoformat() != value:
        raise RuleValidationError(f"{RESTOCK_DATE}: value must be a date, YYYY-MM-DD")
    return parsed.isoformat()


def _vat_rate(value: Any) -> int:
    number = _number(value, rule=VAT_RATE)
    if number != number.to_integral_value() or int(number) not in VAT_RATES_PCT:
        raise RuleValidationError(f"{VAT_RATE}: value must be one of {list(VAT_RATES_PCT)} (%)")
    return int(number)


def _components(value: Any) -> list[dict[str, Any]]:
    rule = PACK_COMPONENTS
    if not isinstance(value, list) or not value:
        raise RuleValidationError(f"{rule}: value must be a non-empty list of components")
    if len(value) > MAX_COMPONENTS:
        raise RuleValidationError(f"{rule}: at most {MAX_COMPONENTS} components")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in value:
        if not isinstance(entry, Mapping) or set(entry) != {"sku", "qty"}:
            raise RuleValidationError(f"{rule}: each component is {{sku, qty}}")
        sku, qty = entry["sku"], entry["qty"]
        if not isinstance(sku, str) or not sku.strip() or len(sku.strip()) > 100:
            raise RuleValidationError(f"{rule}: a component SKU is text of at most 100 characters")
        if isinstance(qty, bool) or not isinstance(qty, int) or not 1 <= qty <= MAX_COMPONENT_QTY:
            raise RuleValidationError(
                f"{rule}: a quantity is a whole number from 1 to {MAX_COMPONENT_QTY}"
            )
        if sku.strip() in seen:
            raise RuleValidationError(f"{rule}: a component SKU appears twice")
        seen.add(sku.strip())
        out.append({"sku": sku.strip(), "qty": qty})
    return out


def _choice(value: Any, *, rule: str, allowed: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise RuleValidationError(f"{rule}: value must be one of {list(allowed)}")
    return value


def _kol_sample(value: Any) -> list[dict[str, Any]]:
    """The shipments of one KOL x product: ``[{handle, qty, sent_on, ship_fee}]``, oldest first."""
    rule = KOL_SAMPLE
    if not isinstance(value, list) or len(value) > MAX_KOL_SAMPLES:
        raise RuleValidationError(f"{rule}: value must be a list of at most {MAX_KOL_SAMPLES}")
    out: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, Mapping) or set(entry) - {"handle", "qty", "sent_on", "ship_fee"}:
            raise RuleValidationError(
                f"{rule}: each shipment is {{handle, qty, sent_on, ship_fee}}"
            )
        handle = entry.get("handle")
        if not isinstance(handle, str) or not handle.strip() or len(handle.strip()) > 120:
            raise RuleValidationError(f"{rule}: handle is the KOL's public account (<= 120)")
        qty = _count(entry.get("qty"), rule=rule, ceiling=MAX_SAMPLE_QTY)
        if qty < 1:
            raise RuleValidationError(f"{rule}: qty must be at least 1")
        try:
            sent = _iso_date(entry.get("sent_on"))
        except RuleValidationError:
            raise RuleValidationError(f"{rule}: sent_on must be a date, YYYY-MM-DD") from None
        fee = _non_negative(entry.get("ship_fee", 0), rule=rule)
        out.append({"handle": handle.strip(), "qty": qty, "sent_on": sent, "ship_fee": fee})
    out.sort(key=lambda e: (e["sent_on"], e["qty"], e["ship_fee"]))
    return out


#: P90 step 4 validators (``sku_cost`` and ``max_discount_pct`` keep their rules above).
_SELLER_INPUT_VALIDATORS: Mapping[str, Any] = {
    PACKAGING: lambda v: _non_negative(v, rule=PACKAGING),
    STOCK: lambda v: _count(v, rule=STOCK, ceiling=MAX_STOCK),
    RESTOCK_DATE: _iso_date,
    PRODUCT_GROUP: lambda v: _choice(v, rule=PRODUCT_GROUP, allowed=PRODUCT_GROUPS),
    ITEM_STATUS: lambda v: _choice(v, rule=ITEM_STATUS, allowed=ITEM_STATUSES),
    KOL_SAMPLE: _kol_sample,
    PACK_COUNT: lambda v: _count_between(v, rule=PACK_COUNT, low=1, high=MAX_PACK_COUNT),
    PACK_COMPONENTS: _components,
    VAT_RATE: _vat_rate,
    VAT_RATE_DEFAULT: _vat_rate,
    EXCLUDED: lambda v: _bool(v, rule=EXCLUDED),
    EXCLUDE_REASON: lambda v: _choice(v, rule=EXCLUDE_REASON, allowed=EXCLUDE_REASONS),
    PRICES_INCLUDE_VAT: lambda v: _bool(v, rule=PRICES_INCLUDE_VAT),
    COST_INCLUDES_VAT: lambda v: _bool(v, rule=COST_INCLUDES_VAT),
    MONTHLY_GMV: lambda v: _non_negative(v, rule=MONTHLY_GMV),
    MONTHLY_ORDERS: lambda v: _count(v, rule=MONTHLY_ORDERS, ceiling=MAX_STOCK),
    MONTHLY_AOV: lambda v: _non_negative(v, rule=MONTHLY_AOV),
    MONTHLY_MARGIN_PCT: lambda v: _pct(
        v, rule=MONTHLY_MARGIN_PCT, low_open=False, high=100, high_open=True
    ),
    MONTHLY_MARKETING_CAP: lambda v: _non_negative(v, rule=MONTHLY_MARKETING_CAP),
}


def _validate_set_by(set_by: str) -> str:
    if set_by not in SET_BY_VALUES:
        raise RuleValidationError(f"set_by must be one of {list(SET_BY_VALUES)}")
    return set_by


def _naive_utc(now: datetime | None) -> datetime:
    return (now or datetime.now(UTC)).astimezone(UTC).replace(tzinfo=None)


async def set_rule(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    rule_key: str,
    scope_ref: str | None,
    value: Any,
    set_by: str,
    set_by_user_id: uuid.UUID | None,
    now: datetime | None = None,
) -> ShopRule:
    """Insert or replace one rule value; flush, no commit."""
    scope, normalised = validate_rule(rule_key, scope_ref or "", value)
    _validate_set_by(set_by)
    row = (
        await session.execute(
            select(ShopRule).where(
                ShopRule.shop_id == shop_id,
                ShopRule.rule_key == rule_key,
                ShopRule.scope_ref == scope,
            )
        )
    ).scalar_one_or_none()
    set_at = _naive_utc(now)
    if row is None:
        row = ShopRule(
            shop_id=shop_id,
            rule_key=rule_key,
            scope_ref=scope,
            value=normalised,
            set_by=set_by,
            set_by_user_id=set_by_user_id,
            set_at=set_at,
        )
        session.add(row)
    else:
        row.value = normalised
        row.set_by = set_by
        row.set_by_user_id = set_by_user_id
        row.set_at = set_at
    await session.flush()
    return row


async def delete_rule(
    session: AsyncSession, shop_id: uuid.UUID, *, rule_key: str, scope_ref: str | None
) -> bool:
    """Unset one rule value (its default applies again). Returns whether a row existed."""
    if rule_key not in RULE_KEYS:
        raise RuleValidationError(f"unknown rule {rule_key!r}")
    row = (
        await session.execute(
            select(ShopRule).where(
                ShopRule.shop_id == shop_id,
                ShopRule.rule_key == rule_key,
                ShopRule.scope_ref == (scope_ref or "").strip(),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return False
    await session.delete(row)
    await session.flush()
    return True


async def _rows(session: AsyncSession, shop_id: uuid.UUID, *keys: str) -> list[ShopRule]:
    stmt = select(ShopRule).where(ShopRule.shop_id == shop_id)
    if keys:
        stmt = stmt.where(ShopRule.rule_key.in_(keys))
    return list((await session.execute(stmt.order_by(ShopRule.scope_ref))).scalars().all())


def _value(row: ShopRule) -> RuleValue:
    return RuleValue(row.value, row.set_by, row.set_by_user_id, row.set_at)


async def get_rules(session: AsyncSession, shop_id: uuid.UUID) -> ShopRules:
    """The shop's rules with defaults applied."""
    rules = ShopRules()
    for row in await _rows(session, shop_id):
        if row.rule_key == STABILITY_BAND:
            rules.stability_band[row.scope_ref] = _value(row)
        elif row.rule_key == PRODUCT_COST:
            rules.product_cost[row.scope_ref] = _value(row)
        elif row.rule_key == MAX_DISCOUNT_PCT:
            rules.max_discount_pct[row.scope_ref] = _value(row)
        elif row.rule_key == MIN_MARGIN_PCT:
            rules.min_margin_pct = _value(row)
        elif row.rule_key == MAX_OPEN_CARDS:
            rules.max_open_cards = _value(row)
        elif row.rule_key == AUTO_LEVERS:
            rules.auto_levers = _value(row)
        elif row.rule_key == PROTECTED_TERMS:
            rules.protected_terms = _value(row)
        elif row.rule_key == CONTENT_TONE:
            rules.content_tone = _value(row)
        elif row.rule_key == BANNED_TERMS:
            rules.banned_terms = _value(row)
        elif row.rule_key == ENGINE_WINDOW:
            rules.engine_window = _value(row)
        elif row.rule_key == SKU_COST:
            rules.sku_cost[row.scope_ref] = _value(row)
        elif row.rule_key in _SHOP_WIDE_OFF_API:
            setattr(rules, row.rule_key, _value(row))
    return rules


def _clamp_open_cards(value: int) -> int:
    return max(MIN_OPEN_CARDS_FLOOR, min(MAX_OPEN_CARDS_CEILING, value))


async def max_open_cards(session: AsyncSession, shop_id: uuid.UUID) -> int:
    """The seller's open-card cap, 30 until set (D24.21 (2))."""
    rows = await _rows(session, shop_id, MAX_OPEN_CARDS)
    if not rows or not isinstance(rows[0].value, int):
        return DEFAULT_MAX_OPEN_CARDS
    return _clamp_open_cards(rows[0].value)


async def auto_levers(session: AsyncSession, shop_id: uuid.UUID) -> frozenset[str]:
    """The levers Juli may execute for this shop; all listing levers until set."""
    rows = await _rows(session, shop_id, AUTO_LEVERS)
    return auto_levers_from_value(rows[0].value if rows else None)


def auto_levers_from_value(value: Any) -> frozenset[str]:
    """:func:`auto_levers` from the stored ``auto_levers`` value (``None``: not set)."""
    if not isinstance(value, list):
        return DEFAULT_AUTO_LEVERS
    return frozenset(str(v) for v in value) & DEFAULT_AUTO_LEVERS


def auto_levers_value_subquery(shop_id: uuid.UUID) -> ScalarSelect[Any]:
    """The stored ``auto_levers`` value as a scalar subquery (P69).

    The same row :func:`auto_levers` reads (first by ``scope_ref``), for a caller that
    reads it in the same statement as something else; decode with
    :func:`auto_levers_from_value`.
    """
    return (
        select(ShopRule.value)
        .where(ShopRule.shop_id == shop_id, ShopRule.rule_key == AUTO_LEVERS)
        .order_by(ShopRule.scope_ref)
        .limit(1)
        .scalar_subquery()
    )


async def configured_max_open_cards(session: AsyncSession, shop_id: uuid.UUID) -> int | None:
    """The seller's open-card cap when one is set, else ``None`` (keep the config)."""
    rows = await _rows(session, shop_id, MAX_OPEN_CARDS)
    if not rows or not isinstance(rows[0].value, int):
        return None
    return _clamp_open_cards(rows[0].value)


async def stability_bands(session: AsyncSession, shop_id: uuid.UUID) -> dict[str, Decimal]:
    """metric key -> the seller's ± % band. Empty when none is set."""
    return {
        row.scope_ref: Decimal(str(row.value))
        for row in await _rows(session, shop_id, STABILITY_BAND)
    }


async def protected_terms(session: AsyncSession, shop_id: uuid.UUID) -> list[str]:
    """The shop's protected terms (listing edits must keep them); empty until set."""
    rows = await _rows(session, shop_id, PROTECTED_TERMS)
    if not rows or not isinstance(rows[0].value, list):
        return []
    return [str(term) for term in rows[0].value if isinstance(term, str) and term.strip()]


async def content_tone(session: AsyncSession, shop_id: uuid.UUID) -> str | None:
    """The seller's "Giọng văn" (``content_tone``), or ``None`` until set."""
    rows = await _rows(session, shop_id, CONTENT_TONE)
    if not rows or not isinstance(rows[0].value, str) or not rows[0].value.strip():
        return None
    return rows[0].value.strip()[:MAX_TONE_LENGTH]


async def banned_terms(session: AsyncSession, shop_id: uuid.UUID) -> list[str]:
    """The seller's "Từ không được dùng" (``banned_terms``); empty until set."""
    rows = await _rows(session, shop_id, BANNED_TERMS)
    if not rows or not isinstance(rows[0].value, list):
        return []
    return list(
        dict.fromkeys(str(t).strip() for t in rows[0].value if isinstance(t, str) and t.strip())
    )


#: P64 (D73.5): the built-in default listing rule every shop has, as data the run reads
#: beside the seller's own rules. Its terms come from the source listing
#: (``services/agent/tools/listing_rules.source_terms_not_in``), never from a list.
SOURCE_NAMES_RULE_VI = (
    "Không ghi tên thương hiệu, nhà sản xuất hay shop nào không có trong tiêu đề sản phẩm gốc."
)
DEFAULT_LISTING_RULES_VI: tuple[str, ...] = (SOURCE_NAMES_RULE_VI,)


async def listing_rules_for_run(session: AsyncSession, shop_id: uuid.UUID) -> dict[str, Any]:
    """The shop's listing rules as the run's opening context carries them (P64, D73.5).

    ``banned_terms`` / ``tone`` / ``protected_terms`` only when the seller set them;
    ``rules`` always (the built-in defaults).
    """
    block: dict[str, Any] = {"rules": list(DEFAULT_LISTING_RULES_VI)}
    banned = await banned_terms(session, shop_id)
    if banned:
        block["banned_terms"] = banned
    tone = await content_tone(session, shop_id)
    if tone:
        block["tone"] = tone
    protected = await protected_terms(session, shop_id)
    if protected:
        block["protected_terms"] = protected
    return block


#: ADR-106 card lever code -> the rule's lever name. Codes absent here
#: (discounts, flash sale, shipping, buy-more) are price/promotion levers:
#: recommendation only, never executable (D13, ADR-109 d.10).
CARD_LEVER_TO_RULE_LEVER: Mapping[str, str] = {
    "title": "title",
    "description": "description",
    "cover_image": "image",
    "attributes": "attributes",
}


def card_lever_code(recommendation_payload: str | Mapping[str, Any] | None) -> str | None:
    """The ADR-106 lever code of a card's ``recommendation_payload``, or ``None``."""
    payload: Any = recommendation_payload
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except json.JSONDecodeError:
            return None
    if not isinstance(payload, Mapping):
        return None
    diagnosis = payload.get("diagnosis")
    lever = diagnosis.get("lever") if isinstance(diagnosis, Mapping) else None
    code = lever.get("code") if isinstance(lever, Mapping) else None
    return str(code) if code else None


def card_lever_allowed(lever_code: str | None, allowed: frozenset[str]) -> bool:
    """Whether a card with this ADR-106 lever code may execute under ``allowed``.

    ``None`` (a card with no ADR-106 lever, e.g. the rule pipeline's legacy
    card) is not judged here and stays executable as before.
    """
    if lever_code is None:
        return True
    rule_lever = CARD_LEVER_TO_RULE_LEVER.get(lever_code)
    return rule_lever is not None and rule_lever in allowed


@dataclass(frozen=True)
class CostImportResult:
    imported: int
    errors: list[str]


async def import_product_costs_csv(
    session: AsyncSession,
    shop_id: uuid.UUID,
    csv_text: str,
    *,
    set_by: str,
    set_by_user_id: uuid.UUID | None,
    now: datetime | None = None,
) -> CostImportResult:
    """Import ``product_id,cost`` rows (D18 catalog upload). Flush, no commit.

    Header row required (``product_id`` and ``cost``; extra columns ignored).
    Bad rows are skipped and reported by line number; good rows are written.
    """
    _validate_set_by(set_by)
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("﻿")))
    fields = {name.strip().lower() for name in reader.fieldnames or []}
    if not {"product_id", "cost"} <= fields:
        raise RuleValidationError("CSV needs a header with product_id and cost columns")
    imported = 0
    errors: list[str] = []
    for line, raw in enumerate(reader, start=2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        product_id = row.get("product_id", "")
        cost = row.get("cost", "").replace(",", "")
        try:
            await set_rule(
                session,
                shop_id,
                rule_key=PRODUCT_COST,
                scope_ref=product_id,
                value=cost,
                set_by=set_by,
                set_by_user_id=set_by_user_id,
                now=now,
            )
        except RuleValidationError as exc:
            errors.append(f"line {line}: {exc}")
            continue
        imported += 1
    return CostImportResult(imported=imported, errors=errors)


# ------------------------------------------- internal keys (w5-r5 t1, D708 ask 2, D684 rule 5)
# rules.py is the one writer of ``shop_rules``. Rows that are not a seller's rule (Ops tunables,
# the OpenAI cap, stock-alert settings, the board import job, the reviewer's draft quota) are
# written here too, through these functions, which skip ``validate_rule``: their callers
# validate their own values. A seller rule key is refused here, so a seller value can only come
# in through ``set_rule``. Each keeps its caller's old columns exactly (``update_keeps``).

#: columns an update may leave as they were (the callers' old behaviour differs per key)
KEEPABLE = frozenset({"set_by", "set_by_user_id"})


def _internal_key(rule_key: str) -> str:
    if rule_key in RULE_KEYS:
        raise RuleValidationError(f"{rule_key!r} is a seller rule: use set_rule")
    if rule_key == BOTTLENECK_ENGINE:
        raise RuleValidationError(f"{rule_key!r} is the owner's switch: use set_bottleneck_engine")
    return rule_key


async def _internal_row(
    session: AsyncSession, shop_id: uuid.UUID, rule_key: str, scope_ref: str
) -> ShopRule | None:
    return (
        await session.execute(
            select(ShopRule).where(
                ShopRule.shop_id == shop_id,
                ShopRule.rule_key == rule_key,
                ShopRule.scope_ref == scope_ref,
            )
        )
    ).scalar_one_or_none()


async def internal_values(
    session: AsyncSession, shop_id: uuid.UUID, rule_keys: Iterable[str]
) -> dict[str, Any]:
    """The shop-wide values (``scope_ref`` empty) of internal keys, by key; a key never set is
    absent."""
    keys = [_internal_key(k) for k in rule_keys]
    rows = (
        await session.execute(
            select(ShopRule.rule_key, ShopRule.value).where(
                ShopRule.shop_id == shop_id,
                ShopRule.rule_key.in_(keys),
                ShopRule.scope_ref == "",
            )
        )
    ).all()
    return {r.rule_key: r.value for r in rows}


async def put_internal_rule(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    rule_key: str,
    value: Any,
    set_by: str,
    set_by_user_id: uuid.UUID | None,
    set_at: datetime,
    scope_ref: str = "",
    update_keeps: frozenset[str] = frozenset(),
) -> ShopRule:
    """Insert or replace one internal row; an update leaves the ``update_keeps`` columns as
    they were. Flush, no commit."""
    _internal_key(rule_key)
    if not update_keeps <= KEEPABLE:
        raise ValueError(f"update_keeps may only name {sorted(KEEPABLE)}")
    row = await _internal_row(session, shop_id, rule_key, scope_ref)
    if row is None:
        row = ShopRule(
            shop_id=shop_id,
            rule_key=rule_key,
            scope_ref=scope_ref,
            value=value,
            set_by=set_by,
            set_by_user_id=set_by_user_id,
            set_at=set_at,
        )
        session.add(row)
    else:
        row.value = value
        if "set_by" not in update_keeps:
            row.set_by = set_by
        if "set_by_user_id" not in update_keeps:
            row.set_by_user_id = set_by_user_id
        row.set_at = set_at
    await session.flush()
    return row


async def delete_internal_rule(
    session: AsyncSession, shop_id: uuid.UUID, *, rule_key: str, scope_ref: str = ""
) -> bool:
    """Remove one internal row; returns whether it existed. Flush, no commit."""
    row = await _internal_row(session, shop_id, _internal_key(rule_key), scope_ref)
    if row is None:
        return False
    await session.delete(row)
    await session.flush()
    return True


async def claim_internal_rule(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    rule_key: str,
    scope_ref: str,
    value: Any,
    set_by: str,
    set_by_user_id: uuid.UUID | None,
    set_at: datetime,
) -> bool:
    """Insert one row only if its key is free (a counter slot): ``False`` when the unique key
    already holds it, under a savepoint so the caller's transaction goes on."""
    _internal_key(rule_key)
    try:
        async with session.begin_nested():
            session.add(
                ShopRule(
                    shop_id=shop_id,
                    rule_key=rule_key,
                    scope_ref=scope_ref,
                    value=value,
                    set_by=set_by,
                    set_by_user_id=set_by_user_id,
                    set_at=set_at,
                )
            )
    except IntegrityError:
        return False
    return True


async def release_internal_rule(
    session: AsyncSession, shop_id: uuid.UUID, *, rule_key: str, scope_ref: str
) -> None:
    """Give a claimed slot back (a Core delete; no commit)."""
    await session.execute(
        delete(ShopRule).where(
            ShopRule.shop_id == shop_id,
            ShopRule.rule_key == _internal_key(rule_key),
            ShopRule.scope_ref == scope_ref,
        )
    )


# ------------------------------------------------ the bottleneck engine switch (D853, D690 (B))
# One per-shop switch for the bottleneck engine's screens (t1: the signals reads) and cards (t3:
# the card sync): a ``shop_rules`` row ``bottleneck_engine`` (shop-wide, value ``true`` /
# ``false``). No row = OFF, for every shop at deploy, the sample shop included: nothing seeds it.
# It is neither a seller rule (not in ``RULE_KEYS``: ``validate_rule`` / ``set_rule`` /
# ``delete_rule`` and both rules routes refuse it) nor an internal row (``_internal_key`` refuses
# it): its ONE writer is :func:`set_bottleneck_engine`, which itself refuses anyone but an active
# Ops operator or admin and is called only by the Ops route, which audits every change.
# FIRST LINE: every file that writes the ``shop_rules`` table in any form (ORM rows, Core and
# Alembic writes, raw SQL, COPY) is pinned by the test with a reason, so a new writer fails until
# it is reviewed. SECOND LINE: the ORM guard below refuses any other unit-of-work insert or update
# of the switch row (a copier of rule rows); it does not see Core / bulk statements or raw SQL,
# which only the first line covers. THIRD LINE (migration 174): a Postgres trigger refuses any
# insert or update of the row unless the transaction carries the writer flag
# (``ENGINE_SWITCH_GUC``), which only :func:`set_bottleneck_engine` sets and clears. It
# is NOT
# ``decision_read_switches`` (the ETL-R5 cut-over, which the decisions backfill sets itself).
# Pinned by ``tests/unit/test_b5_d853_engine_switch.py``.

BOTTLENECK_ENGINE = "bottleneck_engine"
#: the Ops roles that may turn it (``models.ops`` ROLE_OPERATOR, ROLE_ADMIN; not imported, so
#: this module stays inside the signals package's pinned import closure; a test pins equality)
ENGINE_SETTER_ROLES: frozenset[str] = frozenset({"operator", "admin"})
#: the transaction-local Postgres setting migration 174's trigger reads (a test pins equality)
ENGINE_SWITCH_GUC = "juli.bottleneck_engine_writer"
#: set only while :func:`set_bottleneck_engine` flushes its own row (and only there: pinned)
_ENGINE_WRITER: ContextVar[bool] = ContextVar("bottleneck_engine_writer", default=False)


class SwitchForbidden(PermissionError):
    """The caller is not an active Ops operator (or admin)."""


class OpsPrincipal(Protocol):
    """The acting Ops staff member (``services.ops.staff.StaffMember``)."""

    @property
    def role(self) -> str: ...

    @property
    def active(self) -> bool: ...


@event.listens_for(ShopRule, "before_insert")
@event.listens_for(ShopRule, "before_update")
def _only_the_switch_writer(_mapper: Any, _connection: Any, target: ShopRule) -> None:
    """The second line (the table-writer pin is the first): refuse an ORM flush of the switch
    row unless :func:`set_bottleneck_engine` raised :data:`_ENGINE_WRITER` for its own flush.
    Core / ORM-bulk statements, ``text()`` SQL, Alembic and COPY do not pass through here."""
    if target.rule_key == BOTTLENECK_ENGINE and not _ENGINE_WRITER.get():
        raise RuleValidationError(
            f"{BOTTLENECK_ENGINE!r} is the owner's switch: only set_bottleneck_engine writes it"
        )


async def _set_engine_writer_guc(session: AsyncSession, value: str) -> None:
    """Set the trigger's flag for the rest of this transaction (``''`` clears it). Postgres only:
    the SQLite unit substrate has no trigger and no ``set_config``."""
    if session.get_bind().dialect.name == "sqlite":
        return
    await session.execute(
        text("SELECT set_config(:name, :value, true)"),
        {"name": ENGINE_SWITCH_GUC, "value": value},
    )


async def _engine_row(session: AsyncSession, shop_id: uuid.UUID) -> ShopRule | None:
    return (
        await session.execute(
            select(ShopRule).where(
                ShopRule.shop_id == shop_id,
                ShopRule.rule_key == BOTTLENECK_ENGINE,
                ShopRule.scope_ref == "",
            )
        )
    ).scalar_one_or_none()


async def bottleneck_engine_on(session: AsyncSession, shop_id: uuid.UUID) -> bool:
    """Whether the owner turned the bottleneck engine on for this shop (default off).

    Only a stored ``true`` is on. Caller holds the shop's scope; one indexed read, no memo here
    (the signals reads memoise it per request through ``bottleneck_signals.switched_on``)."""
    row = await _engine_row(session, shop_id)
    return row is not None and row.value is True


def _is_ops_operator(by: object) -> bool:
    return getattr(by, "active", None) is True and getattr(by, "role", None) in ENGINE_SETTER_ROLES


async def set_bottleneck_engine(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    on: bool,
    by: OpsPrincipal | None,
    user_id: uuid.UUID | None,
) -> tuple[bool, bool]:
    """Turn the switch on or off as ``by``; returns ``(before, after)``. Flush, no commit.

    Refuses (:class:`SwitchForbidden`) anyone but an active Ops operator or admin: a viewer, a
    seller's ``User``, nobody. The Ops route is the only caller and writes the audit row in the
    same transaction. Two first writes at once: the loser's insert hits the unique key, so it
    re-reads the winner's row (under a savepoint) and goes on from there, never a 500."""
    if not _is_ops_operator(by):
        raise SwitchForbidden("bottleneck_engine: only an Ops operator may turn it")
    if not isinstance(on, bool):
        raise RuleValidationError("bottleneck_engine: value must be true or false")
    row = await _engine_row(session, shop_id)
    before = row is not None and row.value is True
    if before == on:  # no change: nothing written (and nothing to audit)
        return before, on
    now = datetime.now(UTC).replace(tzinfo=None)
    # Whatever else the session holds flushes now, WITHOUT the flag: only this function's own
    # row is ever flushed under it (a foreign switch row pending here meets the guard).
    await session.flush()
    if row is None:
        try:
            async with session.begin_nested():
                await _set_engine_writer_guc(session, "on")  # after the flush, before the row
                session.add(
                    ShopRule(
                        shop_id=shop_id,
                        rule_key=BOTTLENECK_ENGINE,
                        scope_ref="",
                        value=on,
                        set_by="team",
                        set_by_user_id=user_id,
                        set_at=now,
                    )
                )
                token = _ENGINE_WRITER.set(True)
                try:
                    await session.flush()
                finally:  # a ContextVar token: reset in this task, never leaks to another
                    _ENGINE_WRITER.reset(token)
            # a released savepoint keeps the setting: clear it before anything else (the audit)
            await _set_engine_writer_guc(session, "")
            return before, on
        except IntegrityError:  # another caller's first write won the unique key
            await _set_engine_writer_guc(session, "")  # the savepoint rollback cleared it; be sure
            row = await _engine_row(session, shop_id)
            if row is None:
                raise
            before = row.value is True
            if before == on:
                return before, on
    await _set_engine_writer_guc(session, "on")  # before the mutation: no autoflush without it
    row.value, row.set_by, row.set_by_user_id, row.set_at = on, "team", user_id, now
    token = _ENGINE_WRITER.set(True)
    try:
        await session.flush()
    finally:
        _ENGINE_WRITER.reset(token)
    # cleared on success only: a failed flush aborts the transaction, whose rollback reverts the
    # transaction-local flag anyway (a SQL call here would mask the original error)
    await _set_engine_writer_guc(session, "")
    return before, on
