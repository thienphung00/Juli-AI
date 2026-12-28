"""Follow-ups (owner #136, #138): a question about an answer already given is answered from THAT
answer's kept step-4 result, in 1-3 sentences, with no re-run and no frame.

Storage: after each intent's frame the engine emits a ``kept`` event (``keep``): the result's
KEY (topic, scope, entities, period, metrics, card refs) and its figures exactly as the frame
showed them. It is stored with the answer in ``agent_messages.events`` and never streamed to
the seller (``juli_agent_api.events``). The next ask of the conversation receives the recent
answers' kept results (latest first, ``AskRequest.previous``).

Classification (``classify``) is question-scoped and conservative:

- a re-run word ("phân tích lại"), another period, a main question (a new frame's question) or a
  topic other than the result's -> a fresh answer (None);
- otherwise the result the question refers to: the one it names ("thẻ voucher lúc nãy"), else
  the latest one whose entities / metrics the question names (the parser's references:
  product / entity phrases, metric key, time phrase, and its restatement);
- unsure -> fresh. A follow-up whose answer the kept figures cannot give is fresh too.

``answer`` writes the sentences from the kept figures only (code, no model): a figure in it is a
figure of the shown table.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from juli_backend.services.analytics_agent import fmt
from juli_backend.services.analytics_agent.frames import blocks as B
from juli_backend.services.analytics_agent.frames.contract import CARRIED_FRAMES, Step4
from juli_backend.services.analytics_agent.windows import (
    fold,
    has_explicit_range,
    long_days_of,
    window_from_phrase,
)

KEPT_EVENT = "kept"
KEPT_VERSION = 1
#: how many earlier answers a follow-up may refer to
MAX_PREVIOUS = 5
STOP = "follow_up"
MAX_SENTENCES = 3

#: the question asks the whole thing again
_RERUN = re.compile(r"phan tich lai|tinh lai|lam lai|cap nhat lai|xem lai tu dau|chay lai")
#: a new main question (a frame of its own), never a follow-up
_MAIN = re.compile(
    r"giup (toi|minh|em)|toi uu|lap (cac )?phuong an|lap voucher|phan tich (tuan|shop|voucher|"
    r"quang cao|hieu qua)|nen lam gi|tuan sau shop|ke hoach"
)
#: the question points back at an answer
_BACK = re.compile(
    r"\b(vi sao|tai sao|sao|con\b.*\bthi sao|the con|do|nay|vua roi|luc nay|o tren|ben tren|"
    r"bao nhieu|la sao|nghia la gi|chiem)\b"
)
_BREAKDOWN = re.compile(
    r"theo tung|tung (chien dich|phuong an|ma)|chi tiet|\bbang\b|chia theo|so sanh cac"
)
#: topic words: a question naming another topic is a new question
TOPIC_WORDS: dict[str, re.Pattern[str]] = {
    "ads": re.compile(r"quang cao|chien dich|\broas\b|\bcpa\b|ngan sach|\bads\b"),
    "voucher": re.compile(r"voucher|ma giam|phuong an|don tu|\bmuc\b"),
    "week": re.compile(r"\bgmv\b|doanh so|\btuan\b"),
}
_TOPIC_OF = {
    "ads": "ads",
    "voucher_plan": "voucher",
    "voucher_analysis": "voucher",
    "week": "week",
    "comparison": "week",
    "next_steps": "week",
}
#: metric words of a kept result (folded) -> the metric key
METRIC_WORDS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bcpa\b|chi phi moi don"), "cpa"),
    (re.compile(r"hoa von"), "break_even"),
    (re.compile(r"\broas\b"), "roas"),
    (re.compile(r"loi nhuan ?/ ?don|lai moi don|lai/don"), "profit_per_order"),
    (re.compile(r"\blai\b|\blo\b|loi nhuan"), "profit"),
    (re.compile(r"chi phi|\bchi\b|tieu"), "spend"),
    (re.compile(r"\bdon\b"), "orders"),
    (re.compile(r"\bgmv\b|doanh so"), "gmv"),
    (re.compile(r"luot dung"), "uses"),
)
#: the registry metric keys the kept topics carry (the parser's `metric_key` outside them = new)
TOPIC_METRICS: dict[str, set[str]] = {
    "ads": {"roas", "roas_break_even", "ads_spend", "cpa", "profit", "orders", "gmv", "none"},
    "voucher": {"orders", "profit", "aov", "gmv", "cost_voucher", "none"},
    "week": {"gmv", "orders", "ads_spend", "roas", "profit", "none"},
}


# ------------------------------------------------------------------ carry (owner D435)
#
# A follow-up that names neither a product nor a period ("còn lợi nhuận thì sao?") keeps the
# product and the period of the last answered question. Every answered why / lookup intent is
# stored as a small ``carry`` record (the same private ``kept`` event, version ``CARRY_VERSION``)
# holding the slots that ran. Nothing is carried to a question that is not phrased as a
# continuation, that names its own product or period, or after a turn that was not answered.

CARRY_VERSION = 2
#: "còn …", "thế còn …", "vậy còn …", "và …": the question continues the last one
_CONTINUES = re.compile(r"^(?:(?:the|vay|va|thi)\s+)?con\b|^(?:va|vay)\b")
_NOT_ANSWERED = frozenset(
    {"data_missing", "needs_choice", "error", "unsupported", "not_applicable", STOP}
)
_PERIOD_SLOTS = ("time_phrase", "explicit_from", "explicit_to", "named_month")


def carry_of(
    intent: dict[str, Any], dec: dict[str, Any], item_id: str | None, stops: list[str]
) -> dict[str, Any] | None:
    """The record of one answered intent: its product and period (None when it was not answered
    or is not a figure question)."""
    if dec.get("mode", "why") not in ("why", "lookup") or not stops or set(stops) & _NOT_ANSWERED:
        return None
    if dec.get("lookup") in (
        "stock",
        "market_price",
        "open_cards",
        "plan_month",
        "rising_keywords",
    ):
        return None  # now-figures carry no period
    product = str(intent.get("product_phrase") or "").strip() if item_id else ""
    return {
        "v": CARRY_VERSION,
        "question": str(intent.get("raw_text") or ""),
        "item_id": item_id,
        "product_phrase": product,
        "slots": {k: intent.get(k) for k in _PERIOD_SLOTS if intent.get(k)},
        "window": dec.get("window"),
    }


def _own_period(intent: dict[str, Any]) -> bool:
    said = " ".join(str(intent.get(k) or "") for k in ("time_phrase", "raw_text"))
    return bool(
        intent.get("explicit_from")
        or intent.get("explicit_to")
        or intent.get("named_month")
        or window_from_phrase(said)
        or long_days_of(said)
        or has_explicit_range(said)
    )


def carry_into(
    text: str, intents: list[dict[str, Any]], previous: list[dict[str, Any]] | None
) -> dict[str, Any] | None:
    """Fill the one intent of a continuation ("còn lợi nhuận thì sao?") with the last answer's
    product and period slots; returns what the decision step still needs (`carry_dec`), or None
    (nothing carried). The last answered turn only: the newest record, never an older one."""
    # the newest answer's records: its carry, then (when it had a frame) its kept result
    last = next(
        (k for k in (previous or [])[:2] if isinstance(k, dict) and k.get("v") == CARRY_VERSION),
        None,
    )
    if len(intents) != 1 or last is None or not _CONTINUES.search(fold(" ".join(text.split()))):
        return None
    it = intents[0]
    out: dict[str, Any] = {}
    if not it.get("product_phrase") and not it.get("item_id") and last.get("item_id"):
        it["product_phrase"] = last.get("product_phrase") or ""
        out["item_id"] = last["item_id"]
    if not _own_period(it):
        if last.get("slots"):
            it.update(last["slots"])
        elif last.get("window"):
            out["window"] = last["window"]
    return out or None


def carry_dec(dec: dict[str, Any], carried: dict[str, Any] | None) -> dict[str, Any]:
    """The decision of a carried intent: the product that ran, and the preset period that ran."""
    if not carried or dec.get("mode", "why") not in ("why", "lookup"):
        return dec
    if carried.get("item_id") and dec.get("scope") == "product" and not dec.get("item_id"):
        dec = {**dec, "item_id": carried["item_id"]}
    window = carried.get("window")
    if window and not dec.get("window") and dec.get("outcome") in ("go", "needs_choice"):
        remaining = dec.get("remaining") or []
        if dec["outcome"] == "go" or all(r[0] == "window" for r in remaining):
            dec = {k: v for k, v in dec.items() if k != "remaining"}
            dec |= {"outcome": "go", "window": window}
    return dec


# ------------------------------------------------------------------ keep


def keep(rec: Step4, frame: dict[str, Any] | None, lead: str | None) -> dict[str, Any] | None:
    """The kept result of one intent's answer: its key and the figures its frame showed."""
    if frame is None:
        return None
    name = str(frame.get("frame") or "")
    figures = {
        fr: f
        for fr in ("ads", "voucher_plan", "voucher_analysis", *CARRIED_FRAMES)
        if (f := rec.figures(fr))
    }
    v = B.View(rec)
    entities: list[str] = []
    for c in (figures.get("ads") or {}).get("campaigns") or []:
        entities.append(str(c.get("name") or ""))
    for c in v.campaign_rows():
        entities.append(str(c.get("label_vi") or ""))
    for x in (figures.get("voucher_analysis") or {}).get("runs") or []:
        entities.append(str(x.get("name") or ""))
    for res in rec.tools.get("product_margins") or []:  # the products the answer showed
        for p in (res.get("sản_phẩm") or []) if isinstance(res, dict) else []:
            entities.append(str(p.get("tên") or ""))
    rows = [
        {
            "label": str(r.get("chỉ_số") or ""),
            "now": r.get("tuần_này"),
            "before": r.get("tuần_trước"),
            "change": r.get("thay_đổi"),
        }
        for r in B._week_rows(v)
    ]
    dec = rec.decision or {}
    cards = [str(r) for b in frame.get("blocks") or [] for r in b.get("refs") or [] if r]
    item = dec.get("item_id")
    return {
        "v": KEPT_VERSION,
        "question": rec.question,
        "frame": name,
        "topic": _TOPIC_OF.get(name, name),
        "scope": "product" if item else str(dec.get("scope") or "shop"),
        "item_id": item,
        "entities": [e for e in dict.fromkeys(entities) if e],
        "period": {"label": v.window_label(), "preset": dec.get("window")},
        "metrics": sorted(_metrics_of(figures, rows)),
        "cards": cards,
        "figures": figures,
        "rows": rows,
        "blocks": frame.get("blocks") or [],
        "lead": lead or "",
    }


def _metrics_of(figures: dict[str, Any], rows: list[dict[str, Any]]) -> set[str]:
    out: set[str] = set()
    if figures.get("ads"):
        out |= {"roas", "break_even", "profit", "spend", "orders", "profit_per_order", "cpa"}
    if figures.get("voucher_plan"):
        out |= {"orders", "profit", "profit_per_order"}
    if figures.get("voucher_analysis"):
        out |= {"orders", "gmv", "spend", "uses"}
    for r in rows:
        lab = fold(r["label"])
        out |= {k for rx, k in METRIC_WORDS if rx.search(lab)}
    return out


# ------------------------------------------------------------------ classify


@dataclass(frozen=True)
class Pick:
    kept: dict[str, Any]
    reason: str


def _short_keys(name: str) -> set[str]:
    keys = {fold(name)}
    keys.add(fold(B.short_name(name)))
    return {k for k in keys if len(k) >= 3}


def _names(text: str, kept: dict[str, Any]) -> list[str]:
    t = fold(text)
    return [e for e in kept.get("entities") or [] if any(k in t for k in _short_keys(e))]


def _option_named(t: str) -> str | None:
    m = re.search(r"phuong an ([a-d])\b", t)
    return m.group(1).upper() if m else None


def _min_spend_named(t: str) -> float | None:
    m = re.search(r"(?:don |muc )?tu (\d+(?:[.,]\d+)?)\s*(k|nghin|ngan|000)?\b", t)
    if not m:
        return None
    x = float(m.group(1).replace(",", "."))
    return x * 1000 if (m.group(2) or x < 1000) else x


def _metric(t: str) -> str | None:
    for rx, k in METRIC_WORDS:
        if rx.search(t):
            return k
    return None


def _new_period(parsed: dict[str, Any] | None, text: str, kept: dict[str, Any]) -> bool:
    intents = (parsed or {}).get("intents") or []
    phrases = [str(i.get("time_phrase") or "") for i in intents] + [text]
    if any(i.get("explicit_from") or i.get("named_month") for i in intents):
        return True
    for p in phrases:
        preset = window_from_phrase(p)
        if preset and preset != (kept.get("period") or {}).get("preset"):
            return True
    return bool(re.search(r"\b\d{1,2}/\d{1,2}\b", text)) and not any(
        d in str((kept.get("period") or {}).get("label"))
        for d in re.findall(r"\d{1,2}/\d{1,2}", text)
    )


def _other_topic(t: str, kept: dict[str, Any]) -> bool:
    """The question names a topic word of another topic and none of the kept one's."""
    mine = TOPIC_WORDS.get(str(kept.get("topic")))
    named = [k for k, rx in TOPIC_WORDS.items() if rx.search(t)]
    if not named or (mine and mine.search(t)):
        return False
    return str(kept.get("topic")) not in named


def _scope_conflict(parsed: dict[str, Any] | None, text: str, kept: dict[str, Any]) -> bool:
    """A product / entity / metric the parser read that the kept result does not hold."""
    for i in (parsed or {}).get("intents") or []:
        for slot in ("product_phrase", "entity_phrase"):
            said = str(i.get(slot) or "").strip()
            if (
                said
                and not _names(said, kept)
                and fold(said) not in fold(kept.get("question") or "")
            ):
                return True
        mk = str(i.get("metric_key") or "none")
        if mk not in TOPIC_METRICS.get(str(kept.get("topic")), {mk}):
            return True
    return False


def classify(
    text: str, parsed: dict[str, Any] | None, previous: list[dict[str, Any]] | None
) -> Pick | None:
    """The kept result the question follows up on, or None (a fresh answer)."""
    kepts = [k for k in previous or [] if isinstance(k, dict) and k.get("v") == KEPT_VERSION]
    if not kepts or not text.strip():
        return None
    t = fold(" ".join(text.split()))
    restated = fold(str((parsed or {}).get("restated") or ""))
    if _RERUN.search(t) or _MAIN.search(t):
        return None
    if len((parsed or {}).get("intents") or []) > 1:
        return None  # several asks: each is a question of its own
    named_back = bool(re.search(r"luc nay|vua roi|o tren|truoc do", t))
    for k in kepts[:MAX_PREVIOUS]:
        if _other_topic(t, k):
            continue  # this result is another topic; an older one may be the one named
        if _new_period(parsed, text, k) or _scope_conflict(parsed, text, k):
            return None  # the question changes the period / scope of the result it is about
        ents = _names(text, k) or (_names(restated, k) if restated else [])
        metric = _metric(t)
        option = _option_named(t) if k.get("topic") == "voucher" else None
        spend = _min_spend_named(t) if k.get("topic") == "voucher" else None
        if ents or option or spend is not None:
            return Pick(k, "entity")
        if metric and metric in set(k.get("metrics") or []) and (_BACK.search(t) or named_back):
            return Pick(k, "metric")
        topic_rx = TOPIC_WORDS.get(str(k.get("topic")))
        if _BREAKDOWN.search(t) and topic_rx is not None and topic_rx.search(t):
            return Pick(k, "breakdown")
        if named_back and TOPIC_WORDS.get(str(k.get("topic")), re.compile("$^")).search(t):
            return Pick(k, "named")
        return None  # the latest result of its topic is not what the question names: fresh
    return None


# ------------------------------------------------------------------ answer


def _camps(k: dict[str, Any]) -> list[dict[str, Any]]:
    return list(((k.get("figures") or {}).get("ads") or {}).get("campaigns") or [])


def _window(k: dict[str, Any]) -> str:
    return str((k.get("period") or {}).get("label") or "").split(" so với ")[0]


def _ads_answer(text: str, k: dict[str, Any]) -> list[str] | None:
    t = fold(text)
    camps = _camps(k)
    if not camps:
        return None
    named = [c for c in camps if any(key in t for key in _short_keys(str(c.get("name") or "")))]
    metric = _metric(t)
    w = _window(k)
    if not named and metric is None:
        return None
    if re.search(r"\b(vi sao|tai sao|sao)\b", t) and metric == "break_even" and named:
        c = named[0]
        others = [o for o in camps if o is not c]
        if not others or c.get("profit_per_order") is None:
            return None
        o = others[0]
        a, b = c.get("profit_per_order"), o.get("profit_per_order")
        if a is None or b is None:
            return None
        more = "nhiều" if float(a) > float(b) else "ít"
        return [
            f"Vì sản phẩm của {B.short_name(str(c['name']))} lãi {more} hơn mỗi đơn "
            f"({B.show('profit', a)} so với {B.show('profit', b)} của "
            f"{B.short_name(str(o['name']))}), nên chỉ cần ROAS "
            f"{B.show('roas', c.get('break_even_roas'))} là hoà vốn."
        ]
    targets = named or camps
    out: list[str] = []
    for c in targets[:MAX_SENTENCES]:
        n = B.short_name(str(c.get("name") or ""))
        if metric == "cpa":
            if c.get("cpa") is None:
                return None
            cmp = (
                "thấp hơn"
                if c.get("profit_per_order") and c["cpa"] < c["profit_per_order"]
                else "cao hơn"
            )
            tail = (
                f", {cmp} mức hoà vốn {B.show('profit', c['profit_per_order'])}"
                if c.get("profit_per_order") is not None
                else ""
            )
            out.append(
                f"CPA của {n} trong {w} là {B.show('profit', c['cpa'])} mỗi đơn "
                f"({fmt.count(c.get('own_orders'))} đơn, chi {B.show('ads_spend', c.get('spend'))})"
                f"{tail}."
            )
        elif metric == "roas":
            out.append(
                f"ROAS của {n} trong {w} là {B.roas_cell(c.get('roas_own'), c.get('roas_shopee'))}"
                f", hoà vốn {B.show('roas', c.get('break_even_roas'))}."
            )
        elif metric == "break_even":
            out.append(f"ROAS hoà vốn của {n} là {B.show('roas', c.get('break_even_roas'))}.")
        elif metric == "spend":
            out.append(f"{n} chi {B.show('ads_spend', c.get('spend'))} trong {w}.")
        elif metric == "orders":
            out.append(
                f"{n} có {fmt.count(c.get('own_orders'))} đơn từ sản phẩm của chiến dịch trong {w}."
            )
        elif metric == "profit_per_order":
            out.append(
                f"Lợi nhuận mỗi đơn của {n} là {B.show('profit', c.get('profit_per_order'))}."
            )
        else:  # "lãi bao nhiêu" / "còn X thì sao": the campaign's line of the table
            ap = c.get("ads_profit")
            verdict = "" if ap is None else ("lỗ" if ap < 0 else "lãi")
            out.append(
                f"{n} trong {w}: ROAS {B.roas_cell(c.get('roas_own'), c.get('roas_shopee'))}, "
                f"hoà vốn {B.show('roas', c.get('break_even_roas'))}"
                + (
                    f", {verdict} {B.show('profit', abs(float(ap)))} sau quảng cáo."
                    if ap is not None
                    else "."
                )
            )
    return out or None


def _vp_answer(text: str, k: dict[str, Any]) -> list[str] | None:
    t = fold(text)
    f = (k.get("figures") or {}).get("voucher_plan") or {}
    w = f.get("window") or {}
    wtxt = (
        f"{w['start'][8:10]}/{w['start'][5:7]}–{w['end'][8:10]}/{w['end'][5:7]}"
        if w.get("start") and w.get("end")
        else _window(k)
    )
    spend = _min_spend_named(t)
    if spend is not None:
        th = next(
            (
                x
                for x in f.get("thresholds") or []
                if x.get("min_spend") and abs(float(x["min_spend"]) - spend) < 1
            ),
            None,
        )
        if th is None or th.get("share_at_or_above") is None:
            return None
        n = th.get("orders_at_or_above")
        tail = (
            f" ({fmt.count(n)} trên {fmt.count(f.get('orders'))} đơn)"
            if n is not None and f.get("orders") is not None
            else ""
        )
        return [
            f"{B.show('margin', th['share_at_or_above'])} đơn trong {wtxt} đạt từ "
            f"{B.show('gmv', th['min_spend'])}{tail}."
        ]
    letter = _option_named(t)
    opts = {str(o.get("option")): o for o in f.get("options") or []}
    if letter and letter in opts:
        o = opts[letter]
        new: dict[str, Any] = next(
            (
                g
                for g in f.get("groups") or []
                if g.get("option") == letter and g.get("group") == "new"
            ),
            {},
        )
        bits = [
            f"Phương án {letter} ({B._opt_name(o)}): Δ lợi nhuận {B.signed(o.get('delta_profit'))}"
            if o.get("delta_profit") is not None
            else f"Phương án {letter} ({B._opt_name(o)}): {B.NOT_ESTIMABLE_VI}"
        ]
        if new.get("break_even_orders") is not None:
            bits.append(f"cần khoảng {fmt.count(new['break_even_orders'])} đơn mới để có lãi")
        return ["; ".join(bits) + "."]
    if re.search(r"may phuong an|bao nhieu phuong an", t) and opts:
        return [
            f"Thẻ voucher có {len(opts)} phương án: "
            + ", ".join(f"{x} ({B._opt_name(o)})" for x, o in opts.items())
            + "."
        ]
    return None


def _va_answer(text: str, k: dict[str, Any]) -> list[str] | None:
    f = (k.get("figures") or {}).get("voucher_analysis") or {}
    named = _names(text, k)
    out = []
    for x in f.get("runs") or []:
        if str(x.get("name")) in named:
            out.append(
                f"{x['name']}: "
                + (
                    f"{fmt.count(x['uses'])} lượt dùng."
                    if x.get("uses") is not None
                    else "chưa có số lượt dùng."
                )
            )
    return out[:MAX_SENTENCES] or None


def _week_answer(text: str, k: dict[str, Any]) -> list[str] | None:
    t = fold(text)
    if _names(text, k):
        return None  # a product / campaign of the picture: its own figures, not the shop's row
    metric = _metric(t)
    for r in k.get("rows") or []:
        lab = fold(str(r.get("label") or ""))
        if metric and any(rx.search(lab) and key == metric for rx, key in METRIC_WORDS):
            before = B._before_of(str(r.get("before") or ""))
            return [f"{r['label']} kỳ này {r.get('now')}, kỳ trước {before} ({r.get('change')})."]
    return None


def _table(text: str, k: dict[str, Any]) -> dict[str, Any] | None:
    """A small table only when the seller asks for a breakdown: the kept table, as shown."""
    if not _BREAKDOWN.search(fold(text)):
        return None
    for b in k.get("blocks") or []:
        if b.get("rows") and b.get("columns") and not b.get("fold"):
            return {"type": "frame", "frame": "follow_up", "blocks": [b]}
    return None


def answer(text: str, kept: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The follow-up's events (1-3 sentences, a small table only for a breakdown), or None."""
    table = _table(text, kept)
    topic = kept.get("frame")
    fn = {
        "ads": _ads_answer,
        "voucher_plan": _vp_answer,
        "voucher_analysis": _va_answer,
        "week": _week_answer,
        "comparison": _week_answer,
        "next_steps": _week_answer,
    }.get(str(topic))
    sentences = fn(text, kept) if fn else None
    if not sentences and table is None:
        return None
    out: list[dict[str, Any]] = []
    if sentences:
        out.append({"type": "text_delta", "text": " ".join(sentences[:MAX_SENTENCES])})
    if table is not None:
        out.append(table)
    return out


__all__ = [
    "KEPT_EVENT",
    "MAX_PREVIOUS",
    "STOP",
    "Pick",
    "answer",
    "classify",
    "keep",
]
