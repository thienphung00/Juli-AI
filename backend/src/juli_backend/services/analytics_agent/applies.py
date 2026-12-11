"""Does the question's pairing apply? (owner #115) Chat reads the capability table
(`metrics.capabilities`) before it answers: a metric that cannot be measured on the named scope,
or a card kind asked to move a metric it does not move, gets ONE line naming what applies and the
buttons for it, never a figure of another scope or metric under the asked label and never "Juli
chưa có số liệu này" (that stays for pairings that apply but have no data).

The scope is read from the parser's typed slots (`entity_phrase`, `source_phrase`,
`product_phrase`); of the seller's own words only a shop programme's name counts (the parser may
leave it in no slot), never a voucher or a channel word: those also name a metric ("chi phí
voucher"). The metric is the parser's `metric_key`, else a registry label the words name
(accents, shorthand such as "dt thực" folded first), else the metric the phrase names.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from juli_backend.services.analytics_agent import routing, windows
from juli_backend.services.analytics_agent.types import LabelTable
from juli_backend.services.metrics import capabilities as cap
from juli_backend.services.metrics.registry import METRICS

#: the stop reason (and label kind) of a pairing that does not apply
STOP = "not_applicable"
MAX_BUTTONS = 4

_AD_LINE_SCOPE = {
    "ads_product": "dvht_product",
    "ads_shop": "dvht_shop",
    "ads_livestream": "ads_live",
    "ads_other": "ads_other",
}
_ORGANIC = routing.folded(r"organic|tự nhiên")
_KOL = routing.folded(r"\bkol\b|\bkoc\b")


@dataclass(frozen=True)
class Refusal:
    line: str
    buttons: list[dict[str, str]] = field(default_factory=list)


def scope_of(intent: dict[str, Any]) -> str:
    """The capability scope the intent names (its typed slots), else the shop or the product."""
    entity = routing.fold(str(intent.get("entity_phrase") or ""))
    source = routing.fold(str(intent.get("source_phrase") or ""))
    for text in (entity, source):
        if not text:
            continue
        if sid := routing.programme_of(text):
            return sid
        line = next((k for rx, k in routing.AD_LINE_WORDS if rx.search(text)), None)
        if line and routing._AD_WORDS.search(text):
            return _AD_LINE_SCOPE[line]
        for rx, kind in routing.ENTITY_WORDS:
            if rx.search(text) and kind == "voucher":
                return "voucher"
            if rx.search(text) and kind == "affiliate":
                return "kol" if _KOL.search(text) else "affiliate"
        if routing._CAMPAIGN.search(text):
            return "campaign"
        if _ORGANIC.search(text):
            return "organic"
        if routing._AD_WORDS.search(text):
            return "ads"
    # a programme the parser left in the product slot, or in no slot (one-intent message only)
    for said in (intent.get("product_phrase"), intent.get("raw_text")):
        if sid := routing.programme_of(str(said or "")):
            return sid
    return "product" if _product_named(intent) else "shop"


def _product_named(intent: dict[str, Any]) -> bool:
    return bool(intent.get("item_id")) or routing.names_product(intent)


#: #137 (11): a listing change the seller names in words the parser left in no slot ("Tiêu đề
#: sản phẩm có giúp tăng AOV không?"); only the unambiguous listing parts (never "giá")
_KIND_WORDS = tuple(
    (routing.folded(rx), kind)
    for rx, kind in (
        (r"tiêu đề|tên sản phẩm|\btitle\b", "title"),
        (r"ảnh bìa|ảnh đại diện|ảnh chính|cover", "cover_image"),
        (r"dòng đầu (của )?mô tả|mô tả", "description_first_line"),
    )
)


def kind_of(intent: dict[str, Any]) -> str | None:
    """The card kind the seller asks about: the parser's `card_kind`, else the kind a create
    request builds, else a listing part the seller's own words name (one-intent message)."""
    k = intent.get("card_kind")
    if k and k != "none" and k in cap.MOVES:
        return str(k)
    said = routing.fold(str(intent.get("raw_text") or ""))
    if said and intent.get("question_type") != "create_card":
        for rx, kind in _KIND_WORDS:
            if rx.search(said) and kind in cap.MOVES:
                return kind
    if intent.get("question_type") == "create_card":
        from juli_backend.services.analytics_agent.create_card import ENGINE_KIND

        # the parse flattens the schema's `card` object (routing.flatten_card)
        ct = str(intent.get("card_type") or (intent.get("card") or {}).get("card_type") or "none")
        if ct != "none":
            k = ENGINE_KIND.get(ct, "min_spend_voucher" if ct == "voucher" else ct)
            return k if k in cap.MOVES else None
    return None


#: seller shorthand -> the registry label's words (matched on folded text); English words for
#: the stock labels the parser leaves without a key ("restock units", "units per day")
_SHORTHAND = tuple(
    (routing.folded(rx), routing.fold(full))
    for rx, full in (
        (r"\bdt\s*thực\b|\bdtt\b", "doanh thu thực"),
        (r"\bdt\b", "doanh thu"),
        (r"\bcp\b", "chi phí"),
        (r"\bln\b", "lợi nhuận"),
        (r"\brestock(ing)?\b", "cần nhập thêm"),
        (r"\bunits? (sold )?per day\b", "bán / ngày"),
        (r"\bdays? (of stock )?left\b", "còn bán được (ngày)"),
    )
)
#: the registry's percentage labels and the stock labels, longest first: the ones sellers shorten
#: ("đóng gói (% dt thực)", "bán / ngày") and the parser most often leaves without a key. Short
#: labels ("Combo", "Voucher", "Quảng cáo", "Khuyến mãi") also name a programme, a channel or a
#: card, so they never stand in for a metric here
_LABELS = sorted(
    (
        (routing.fold(m.label_vi), k)
        for k, m in METRICS.items()
        if "%" in m.label_vi or k in cap.STOCK
    ),
    key=lambda lk: -len(lk[0]),
)
#: the agent's metric key -> the registry key (routing.REGISTRY_TO_AGENT reversed)
_AGENT_TO_REGISTRY = {a: r for r, a in routing.REGISTRY_TO_AGENT.items()}


def _norm(text: str) -> str:
    t = re.sub(r"\s+", " ", routing.fold(text))
    for rx, full in _SHORTHAND:
        t = rx.sub(full, t)
    return re.sub(r"\(\s*", "(", t)


def _label_in(text: str, label: str) -> bool:
    """`label` as whole words of `text` (both normalised): "ctr" is not inside "ctor"."""
    return re.search(rf"(?<!\w){re.escape(_norm(label))}(?!\w)", text) is not None


def metric_of(intent: dict[str, Any]) -> str | None:
    """The registry key the intent asks about: the parser's typed `metric_key`, else the longest
    registry label in the seller's words (one-intent message) or the metric phrase, else the
    metric the phrase names (`routing.named_metric_of`, the router's own safety net). Paid
    sample 29/11: "lợi nhuận combo" with no key answered the shop's profit."""
    mk = intent.get("metric_key")
    if mk and mk != "none" and mk in METRICS:
        return str(mk)
    if intent.get("question_type") not in ("status", "why_changed", "compare"):
        return None
    for text in (intent.get("raw_text"), intent.get("metric_phrase")):
        t = _norm(str(text or ""))
        for label, key in _LABELS:
            if t and _label_in(t, label):
                return key
    agent = routing.named_metric_of(intent)
    if agent is None:
        return None
    key = _AGENT_TO_REGISTRY.get(agent, agent)
    return key if key in METRICS else None


_metric = metric_of


def _period_vi(intent: dict[str, Any]) -> str:
    p = windows.PERIOD_VI.get(windows.window_from_phrase(intent.get("time_phrase")) or "")
    return f" {p.lower()}" if p else ""


def _kind_label(labels: LabelTable, kind: str) -> str:
    got = labels.kind(kind)
    if got != kind:
        return got
    from juli_backend.services.shopee_recommendations.kinds import KINDS

    return KINDS[kind].label if kind in KINDS else kind


def _scope_button(metric: str, scope: str, when: str) -> dict[str, str]:
    m, s = cap.metric_label(metric), cap.SCOPES[scope].label_vi
    text = m if scope == "shop" else f"{m} {s}"
    return {"label_vi": s, "text": f"{text}{when}"}


def refusal(intent: dict[str, Any], labels: LabelTable) -> Refusal | None:
    """The one line + buttons when the intent's pairing does not apply, else None."""
    if routing.traffic_question(intent):  # B10: the traffic set, by code (`traffic_table`)
        return None
    if routing.now_route(intent) is not None:
        return (
            None  # B2: stock / market price are answered by code (`now_answers`), shop or product
        )
    metric = _metric(intent)
    kind = kind_of(intent)
    if metric is None or intent.get("question_type") == "explain_card":
        return None  # nothing named (J11 offers instead)
    if intent.get("question_type") == "other" and kind is None:
        return None  # not about the shop's data; a named change + metric still pairs (#137 11)
    if kind is None and routing.entity_kind(intent) == "ads_total":
        return None  # the ads' profit after ads has its own answer (`entities`)
    when = _period_vi(intent)
    if kind is not None and routing.ranking_of(intent) != "none":
        kind = None  # a list ("chiến dịch nào đang lỗ", "top sản phẩm") is a data question
    if kind is not None:
        if cap.moves(kind, metric):
            return None
        from juli_backend.services.analytics_agent import levers

        m = cap.metric_label(metric)
        names = [
            _kind_label(labels, k)
            for k in cap.kinds_moving(metric, levers.card_kinds(None))[:MAX_BUTTONS]
        ]
        return Refusal(
            cap.kind_line(kind, _kind_label(labels, kind), metric),
            [{"label_vi": n, "text": f"{n} để tăng {m}"} for n in names],
        )
    scope = scope_of(intent)
    if scope not in ("shop", "product") and _product_named(intent):
        if not cap.SCOPES[scope].per_product:
            alt = [s for s in (scope, "product") if cap.measurable(s, metric)]
            return Refusal(
                cap.scope_line(scope, metric, per_product=True),
                [_scope_button(metric, s, when) for s in alt],
            )
    checked = scope
    if scope == "shop" and routing.ranking_of(intent) in ("top", "decline"):
        checked = "product"  # a ranking lists products: the metric is read per product
    if cap.measurable(checked, metric):
        return None
    return Refusal(
        cap.scope_line(checked, metric),
        [_scope_button(metric, s, when) for s in cap.short_scopes(metric)[:MAX_BUTTONS]],
    )


def channel_refusal(metric: str, labels: LabelTable, intent: dict[str, Any]) -> Refusal | None:
    """A channel split (`channel_breakdown`) of a metric the split does not carry
    (`metric_view.METRICS`: the funnel and sales figures), e.g. a cost: one line and the button
    for the figure itself, never a crash nor another metric's split. `metric` is the route's
    (agent) key; the parser's own registry key wins when it names one the route lost (the
    router's fallback would split GMV under a "Giá vốn" question). None when the split applies."""
    from juli_backend.services.shopee_analytics.metric_view import METRICS as SPLIT

    asked = metric_of(intent)
    if asked and not asked.startswith("cost_"):
        asked = None  # only a cost the route lost overrides it (a channel's GMV stays a split)
    agent = routing.REGISTRY_TO_AGENT.get(asked, asked) if asked else metric
    if agent in SPLIT:
        return None
    key = asked or next((r for r, a in routing.REGISTRY_TO_AGENT.items() if a == metric), metric)
    m = labels.metric(agent) if labels.metric(agent) != agent else cap.metric_label(key)
    return Refusal(
        f"{m} không chia theo kênh.", [{"label_vi": m, "text": f"{m}{_period_vi(intent)}"}]
    )


def events(r: Refusal) -> list[dict[str, Any]]:
    """The seller's events: the one line, then the buttons (asked as a new question)."""
    out: list[dict[str, Any]] = [
        {"type": "label", "stop_reason": STOP, "text_vi": r.line, "detail_vi": None}
    ]
    if r.buttons:
        out.append({"type": "more", "items": r.buttons})
    return out


__all__ = [
    "STOP",
    "Refusal",
    "channel_refusal",
    "events",
    "kind_of",
    "metric_of",
    "refusal",
    "scope_of",
]
