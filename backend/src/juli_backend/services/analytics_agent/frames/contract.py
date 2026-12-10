"""The step-4 -> step-5 contract of the frames (owner #128).

Steps 1-4 decide and compute; step 5 (the frame writer) only lays out what step 4 handed over.
A frame reads the `Step4` record below and nothing else: no session, no engine, no window of its
own. Every figure a frame shows is a field here; a field that is absent (or None) renders "—"
or the block that needs it is left out. NULL is never 0.

Where step 4 puts the figures (T1, D1-D3): a `"figures"` dict on

- a `data_answer` event (`event["figures"]`), or
- an advisor tool result (`result["figures"]`, any tool: `campaigns`, `week_summary`, ...),

with `"frame"` naming which figures they are (`"ads"`, `"ads_total"`, `"voucher_plan"`,
`"voucher_analysis"`, `"comparison"`). Several carriers of the same frame are merged, later keys
winning. Money is in đồng (float), rates are fractions (0.109 = 10.9 %), ROAS is a ratio, dates
are ISO strings.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict

FIGURES_KEY = "figures"
FrameName = Literal[
    "ads", "ads_total", "voucher_plan", "voucher_analysis", "comparison", "next_steps"
]
#: figures that only ride a data answer (no frame of their own): the stock and the market price
#: of B2, kept with the answer (`followup.keep`) and read by the validator as evidence
CARRIED_FRAMES = ("stock", "market_price")


class WindowFig(TypedDict, total=False):
    """The frame's own window: what step 1-4 chose. A frame never picks another."""

    #: ISO dates, inclusive
    start: str
    end: str
    #: the seller's words for it, as step 1-3 resolved them ("7 ngày qua", "tuần sau")
    phrase_vi: str


# ------------------------------------------------------------------ ads (D1)


class UnderBudgetDay(TypedDict, total=False):
    day: str  # ISO
    spend: float
    budget: float


class AdsCampaign(TypedDict, total=False):
    """One campaign over the frame's window. A campaign is a campaign: never "sản phẩm"."""

    key: str  # campaign id (never shown)
    name: str
    running: bool
    #: GMV of the campaign's own products ÷ spend
    roas_own: float | None
    #: Shopee's ROAS (includes other products' orders); shown in brackets when different
    roas_shopee: float | None
    break_even_roas: float | None
    #: "cả shop" when the break-even is the shop's, not the campaign products'
    break_even_scope: str | None
    spend: float | None
    gmv_own: float | None
    #: Shopee direct_order of the campaign's own products
    own_orders: float | None
    profit_per_order: float | None
    cpa: float | None
    break_even_cpa: float | None
    #: own_orders × (profit_per_order − cpa) (#121)
    ads_profit: float | None
    under_budget_days: list[UnderBudgetDay]


class AdsChange(TypedDict, total=False):
    """One recommended change (the engine card behind it, F6)."""

    kind: str  # card kind (never shown)
    campaign_key: str | None
    title_vi: str
    #: engine Δ lợi nhuận / ngày; None = not estimable (then `reason_vi`)
    delta_profit_per_day: float | None
    reason_vi: str | None
    #: "Nháp" (a draft) or "Đã có" (an open card)
    status_vi: str
    #: the card behind it (the draft's `draft_ref`, or an open card's code): the Chat links it
    draft_ref: str | None
    card_code: str | None


class AdsLine(TypedDict, total=False):
    """Ads cost outside the campaigns (the ads report's Shop+ / Livestream / Khác lines)."""

    label_vi: str
    spend: float | None  # None while the ads report does not cover every day of the window


class AdsFigures(TypedDict, total=False):
    frame: Literal["ads"]
    window: WindowFig
    campaigns: list[AdsCampaign]
    changes: list[AdsChange]
    #: "đã biết chi phí 82 % GMV"
    known_cost_vi: str
    #: with the campaigns' spend these add up to `total_spend`, the shop's ads cost
    lines: list[AdsLine]
    total_spend: float | None


# ------------------------------------------------------------------ the whole ads


class AdsPeriodFig(TypedDict, total=False):
    spend: float | None
    gmv: float | None  # every credited order (owner #121)
    roas: float | None
    #: GMV x (1 − cancel rate) ÷ ROAS hoà vốn − spend; the only source of lãi / lỗ
    profit_after_ads: float | None


class AdsTotalFigures(TypedDict, total=False):
    frame: Literal["ads_total"]
    window: WindowFig
    now: AdsPeriodFig
    before: AdsPeriodFig


# ------------------------------------------------------------------ voucher plan (D2)


class VoucherThreshold(TypedDict, total=False):
    """One minimum order value (đơn tối thiểu) of an option."""

    option: str  # "A", "B", ...
    min_spend: float
    discount: float
    #: share of the base window's orders whose value (as the tabs) is >= min_spend
    share_at_or_above: float | None
    profit_per_order_without: float | None
    profit_per_order_with: float | None


class VoucherGroup(TypedDict, total=False):
    option: str
    group: Literal["above", "moving_up", "new"]
    orders: float | None
    delta_profit: float | None
    #: for `new`: orders needed to break even (a threshold, never a result)
    break_even_orders: float | None


class VoucherOption(TypedDict, total=False):
    """One version of the (single) voucher card, from the engine."""

    option: str
    min_spend: float
    discount: float
    delta_profit: float | None  # over the plan window
    low: float | None
    high: float | None
    days: int | None
    reason_vi: str | None  # why not estimable


class VoucherPlanFigures(TypedDict, total=False):
    frame: Literal["voucher_plan"]
    window: WindowFig  # the base
    plan_window: WindowFig
    orders: float | None
    aov: float | None
    #: profit after fees, before ads, ÷ GMV
    margin_rate: float | None
    fee_rate: float | None
    voucher_orders: float | None
    voucher_cost: float | None
    thresholds: list[VoucherThreshold]
    groups: list[VoucherGroup]
    options: list[VoucherOption]
    assumptions_vi: list[str]
    known_cost_vi: str


# ------------------------------------------------------------------ voucher analysis (D3)


class VoucherRun(TypedDict, total=False):
    name: str
    start: str
    end: str
    uses: float | None
    orders: float | None
    gmv: float | None
    cost: float | None
    profit: float | None  # Δ lợi nhuận vs not running, when step 4 has it


class VoucherAnalysisFigures(TypedDict, total=False):
    frame: Literal["voucher_analysis"]
    window: WindowFig
    runs: list[VoucherRun]
    total: VoucherRun


# ------------------------------------------------------------------ stock, market price (B2)


class StockFigures(TypedDict, total=False):
    """`DataPort.stock_needs` as `restock.to_json` gives it (the Kế hoạch "Tồn kho" numbers)."""

    frame: Literal["stock"]
    lead_days: int
    cover_days: int
    products: list[dict[str, Any]]


class MarketPriceFigures(TypedDict, total=False):
    """`market_price.seller_view`: only what the seller may see of the market."""

    frame: Literal["market_price"]
    item_id: str
    name: str
    median: float | None
    average: float | None
    n_similar: int | None
    unit: str | None
    keyword: str | None
    collected_on: str | None
    stale: bool
    own_price_per_unit: float | None
    own_vs_median_pct: float | None
    own_vs_average_pct: float | None


# ------------------------------------------------------------------ comparison


class ComparisonRow(TypedDict, total=False):
    metric: str  # registry key: picks the format
    label_vi: str
    now: float | None
    before: float | None


class ComparisonFigures(TypedDict, total=False):
    """Optional: without it the frame reads the chain's `path` / the lookup's before / now."""

    frame: Literal["comparison"]
    window: WindowFig
    before_window: WindowFig
    headline: list[ComparisonRow]
    drivers: list[ComparisonRow]


# ------------------------------------------------------------------ the record


@dataclass
class Step4:
    """What steps 1-4 produced for ONE intent: the frame's only input."""

    #: the intent's events (data_answer, path, label, card, meta, lead, text ...)
    events: list[dict[str, Any]]
    #: `AnswerResult.cards` of this intent (full engine card JSON per draft_ref)
    cards: list[dict[str, Any]] = field(default_factory=list)
    #: advisor tool name -> its results, in call order
    tools: dict[str, list[Any]] = field(default_factory=dict)
    #: the advisor's draft attempts (diagnosis)
    drafts: list[dict[str, Any]] = field(default_factory=list)
    #: the decision of steps 1-3 (mode, metric, window ...); read only for the frame's name
    decision: dict[str, Any] = field(default_factory=dict)
    #: the why-chains' JSON (`ChainResult.json`) of this intent
    chains: list[dict[str, Any]] = field(default_factory=list)
    #: the platform's `LabelTable` (static words, not data)
    labels: Any = None
    question: str = ""

    def figures(self, frame: str) -> dict[str, Any]:
        """The merged `figures` of `frame` from every carrier (events, then tool results)."""
        out: dict[str, Any] = {}
        carriers: list[Any] = [e for e in self.events if e.get("type") == "data_answer"]
        carriers += [r for rs in self.tools.values() for r in rs]
        for c in carriers:
            f = c.get(FIGURES_KEY) if isinstance(c, dict) else None
            if isinstance(f, dict) and f.get("frame") == frame:
                out.update(f)
        return out


__all__ = [
    "CARRIED_FRAMES",
    "FIGURES_KEY",
    "AdsCampaign",
    "AdsChange",
    "AdsFigures",
    "AdsLine",
    "AdsPeriodFig",
    "AdsTotalFigures",
    "ComparisonFigures",
    "ComparisonRow",
    "FrameName",
    "MarketPriceFigures",
    "Step4",
    "StockFigures",
    "UnderBudgetDay",
    "VoucherAnalysisFigures",
    "VoucherGroup",
    "VoucherOption",
    "VoucherPlanFigures",
    "VoucherRun",
    "VoucherThreshold",
    "WindowFig",
]
