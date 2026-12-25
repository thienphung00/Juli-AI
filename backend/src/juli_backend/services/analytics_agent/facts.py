"""What the writer is given, and the check that its text only uses that (E6 numbers check).

Since t2-chat-gold (D467 point 9, D469 C3 / Q133) a given value may carry its metric, window
and scope (`Fact`). A number in the text must then match a given value on all four: when its
clause names a metric (the registry's `label_vi` / `short_vi` / `aliases_vi`), a period
("dd/mm – dd/mm") or a scope ("cả shop", a product name), a value given for another metric,
period or scope does not trace it. That is the Q133 rule: a figure is never shown under a
nearby metric's name. A value given without tags (a contribution share, a pre-computed total)
traces on value alone, as before.

The writer never does arithmetic: every % change, daily average and difference is pre-computed here
and pre-formatted in the app's Vietnamese format. `numbers_check` then requires every number with
>= 3 digits and every % in the explanation to trace to a value the writer was given (the same value
rounded or re-expressed is fine: 183,755 -> "183,800", "184 nghìn"; 0.0307 -> "3.07 %").
Card figures (ΔGMV, Δ lợi nhuận, P50, version values) are never allowed in the text.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from juli_backend.services.analytics_agent import fmt
from juli_backend.services.analytics_agent.types import LabelTable

RATES = {"ctr", "ctor", "margin", "cost_ratio"}
ADDITIVE = {
    "gmv",
    "orders",
    "units",
    "views",
    "clicks",
    "profit",
    "ads_spend",
    "ads_gmv",
    "net_revenue",
    "cost_total",
    "cost_ads",
    "cost_affiliate",
    "cost_offers",
}
KNOWN = ADDITIVE | RATES | {"aov", "roas"}
SCALE = {"nghìn": 1e3, "ngàn": 1e3, "k": 1e3, "triệu": 1e6, "tr": 1e6, "tỷ": 1e9}


#: Chat's chain metric ids -> the registry id whose Vietnamese names the text uses
CHAT_TO_REGISTRY = {
    "ads_spend": "cost_ads",
    "ads_gmv": "placed_ad_gmv",
    "cost_ratio": "cost_total_pct",
}
SHOP_SCOPE = "shop"
_SHOP_WORDS = re.compile(r"\b(?:cả|toàn) shop\b", re.I)


@dataclass(frozen=True)
class Fact:
    """One given value with what it is: registry metric, window ("dd/mm-dd/mm"), scope."""

    value: float
    pct: bool
    metric: str | None = None
    window: str | None = None
    scope: str | None = None


def window_key(a: date, b: date) -> str:
    """The window as the text names it (day/month, no year)."""
    return f"{a.day:02d}/{a.month:02d}-{b.day:02d}/{b.month:02d}"


@dataclass
class Facts:
    """Values the writer was given: `plain` in their own unit, `pct` as percent numbers; `tagged`
    the same values with their metric / window / scope where they are known."""

    plain: list[float] = field(default_factory=list)
    pct: list[float] = field(default_factory=list)
    tagged: list[Fact] = field(default_factory=list)

    def add(
        self,
        metric: str,
        v: float | None,
        *,
        window: str | None = None,
        scope: str | None = None,
    ) -> None:
        if v is None:
            return
        rid = CHAT_TO_REGISTRY.get(metric, metric)
        if metric in RATES:
            self.pct.append(100 * v)
            self.tagged.append(Fact(100 * v, True, rid, window, scope))
        else:
            self.plain.append(v)
            self.plain.append(abs(v))
            for x in {v, abs(v)}:
                self.tagged.append(Fact(x, False, rid, window, scope))

    def add_pct(
        self, v: float | None, *, metric: str | None = None, window: str | None = None,
        scope: str | None = None,
    ) -> None:  # fmt: skip
        if v is not None:
            self.pct += [v, abs(v)]
            if metric is not None or window is not None or scope is not None:
                rid = CHAT_TO_REGISTRY.get(metric, metric) if metric else None
                for x in {v, abs(v)}:
                    self.tagged.append(Fact(x, True, rid, window, scope))


def _change(
    metric: str,
    now: float | None,
    before: float | None,
    facts: Facts,
    *,
    scope: str | None = None,
) -> dict[str, str] | None:
    """% change (or points for a rate) and the difference, pre-formatted; recorded in `facts`."""
    if now is None or before is None:
        return None
    out: dict[str, str] = {}
    if metric not in RATES and before > 0:  # a % only on a positive base; a rate changes in points
        rel = 100 * (now - before) / before
        facts.add_pct(rel, metric=metric, scope=scope)
        out["thay_đổi"] = ("tăng " if rel > 0 else "giảm ") + fmt.decimal(abs(rel), 1) + " %"
    diff = now - before
    if metric in RATES:
        facts.add_pct(100 * diff, metric=metric, scope=scope)
        out["chênh_lệch"] = fmt.decimal(100 * abs(diff), 2) + " điểm %"
    else:
        facts.add(metric, diff, scope=scope)
        out["chênh_lệch"] = fmt.value(metric, abs(diff))
    return out


def _metric_of(f: dict[str, Any], chain_metric: str) -> str:
    if chain_metric == "cost_ratio" and f["level"] in ("product", "endpoint.product", "line"):
        return "cost_total"
    sub = f["node"].partition(".")[2]
    for cand in (sub, f["node"]):
        if cand in KNOWN:
            return cand
    return chain_metric if f["level"] == "shop" else chain_metric


def _scope_of(f: dict[str, Any]) -> str | None:
    """A finding's scope as the text names it: the shop, or the product's name."""
    if f["level"] == "shop":
        return SHOP_SCOPE
    if f["level"] in ("product", "endpoint.product"):
        return str(f["node_vi"])
    return None  # a source / line row: named by its own label, not checked as a scope


def writer_input(chain_json: dict[str, Any], labels: LabelTable) -> tuple[dict[str, Any], Facts]:
    """The writer's view of one chain, with every derived number pre-computed, and the Facts."""
    facts = Facts()
    chain_metric = chain_json["metric"]
    window = chain_json["window"]
    n_days = 1
    cur_w = prev_w = None
    if window.get("cur"):
        a, b = (date.fromisoformat(x) for x in window["cur"])
        n_days = (b - a).days + 1
        cur_w = window_key(a, b)
    if window.get("prev"):
        prev_w = window_key(*(date.fromisoformat(x) for x in window["prev"]))
    usual = bool(window.get("same_weekday"))
    steps = []
    for f in chain_json["findings"]:
        m = _metric_of(f, chain_metric)
        row: dict[str, Any] = {
            "mức": f["level"],
            "đối tượng": f["node_vi"],
            "trước": fmt.value(m, f["before"]),
            "sau": fmt.value(m, f["now"]),
        }
        scope = _scope_of(f)
        facts.add(m, f["now"], window=cur_w, scope=scope)
        facts.add(m, f["before"], window=prev_w, scope=scope)
        row.update(_change(m, f["now"], f["before"], facts, scope=scope) or {})
        if m in ADDITIVE and f["now"] is not None and f["before"] is not None and n_days > 1:
            a_now, a_before = f["now"] / n_days, f["before"] / n_days
            facts.add(m, a_now, window=cur_w, scope=scope)
            facts.add(m, a_before, window=prev_w, scope=scope)
            row["trung_bình_ngày"] = {"sau": fmt.value(m, a_now), "trước": fmt.value(m, a_before)}
        elif usual and m in ADDITIVE:
            row["thường_ngày"] = fmt.value(
                m, f["before"]
            )  # `before` is the mean of the same weekdays
        if f["contribution_pct"] is not None:
            facts.add_pct(f["contribution_pct"])
            row["tỷ_trọng_%"] = fmt.decimal(abs(f["contribution_pct"]), 0)
        steps.append(row)
    summary: dict[str, Any] = {}
    if chain_json.get("explained_share") is not None:
        pct = 100 * chain_json["explained_share"]
        facts.add_pct(pct)
        summary["phần_giải_thích_%"] = fmt.decimal(pct, 0)
    shares = [
        f["contribution_pct"]
        for f in chain_json["findings"]
        if f["contribution_pct"] is not None and f["level"] in ("source", "product", "line")
    ]
    if len(shares) > 1:
        total = sum(abs(s) for s in shares[:2])
        facts.add_pct(total)
        summary["tổng_hai_mục_lớn_nhất_%"] = fmt.decimal(total, 0)
    from juli_backend.services.analytics_agent.writer import STOP_VI

    prod = chain_json.get("product") or {}
    scope = (
        f"sản phẩm {prod.get('name') or prod.get('item_id')}" if prod.get("item_id") else "cả shop"
    )
    inp = {
        "phạm_vi": scope,  # the entity every number below belongs to (never a product under "shop")
        "kỳ": window["label_vi"],
        "kết_luận": STOP_VI.get(chain_json["stop_reason"], ""),
        "chi_tiết": steps,
        "tóm_tắt": summary,
        "sự_kiện": [e["kind"] for e in chain_json.get("events", [])],
    }
    return inp, facts


# ------------------------------------------------------------------ the check

_DATE = re.compile(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b|\b20\d{2}\b")
_NUM = re.compile(
    r"(?<![\w,.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*"
    r"(%|điểm\s*%|nghìn|ngàn|triệu|tỷ|tr\b|k\b|đ(?!\w)|₫)?"
)
_CARD_WORDS = re.compile(r"\bP50\b|Δ", re.I)


def _tokens(text: str) -> list[tuple[str, float, float, bool]]:
    """(raw, value, rounding tolerance, is_percent) for every number worth checking."""
    out = []
    for m in _NUM.finditer(_DATE.sub(" ", text)):
        ip, frac, unit = m.group(1), m.group(2) or "", m.group(3) or ""
        digits = ip.replace(",", "")
        is_pct = unit.endswith("%")
        if len(digits) < 3 and not is_pct:
            continue
        scale = SCALE.get(unit, 1.0)
        value = float(f"{digits}.{frac}" if frac else digits) * scale
        if frac:
            step = 10 ** -len(frac)
        else:
            step = 10 ** (len(digits) - len(digits.rstrip("0"))) if digits.strip("0") else 1
        out.append((m.group(0).strip(), value, step * scale / 2 + 1e-9, is_pct))
    return out


_CLAUSE = re.compile(r"[;\n]|[,:](?!\d)|\.(?!\d)")
_RANGE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/\d{2,4})?\s*(?:–|-|—|đến)\s*(\d{1,2})/(\d{1,2})")
_SCOPE_MARK = "\ue000"  # a private-use mark: a masked scope name, with no digit in it


def _metric_aliases() -> list[tuple[str, re.Pattern[str]]]:
    """(registry id, pattern) for every Vietnamese name of a registry metric, longest first."""
    from juli_backend.services.metrics.registry import METRICS

    names: list[tuple[str, str]] = []
    for mid, m in METRICS.items():
        for name in {m.label_vi, m.short_vi, *m.aliases_vi}:
            if name and len(name) >= 2:
                names.append((mid, name))
    names.sort(key=lambda x: -len(x[1]))
    return [(mid, re.compile(rf"(?<!\w){re.escape(n)}(?!\w)", re.I)) for mid, n in names]


_ALIASES: list[tuple[str, re.Pattern[str]]] | None = None


#: a count word right after a number that no registry name covers: "150 sản phẩm" are units
_UNIT_WORDS: list[tuple[re.Pattern[str], set[str]]] = [
    (re.compile(r"(?:sản phẩm|món)(?!\w)", re.I), {"units"}),
]
_RESPECTIVELY = re.compile(r"lần lượt", re.I)


def _names(clause: str) -> list[tuple[int, int, set[str]]]:
    """Every metric name of the clause as (start, end, registry ids), in order, the longest name
    winning where names overlap (a name two metrics share means either)."""
    global _ALIASES
    if _ALIASES is None:
        _ALIASES = _metric_aliases()
    spans: dict[tuple[int, int], set[str]] = {}
    for mid, rx in _ALIASES:
        for m in rx.finditer(clause):
            spans.setdefault((m.start(), m.end()), set()).add(mid)
    out: list[tuple[int, int, set[str]]] = []
    for (a, b), ids in sorted(spans.items(), key=lambda x: (x[0][0], -(x[0][1] - x[0][0]))):
        if out and a < out[-1][1]:
            continue
        out.append((a, b, ids))
    return out


def _named_metric(clause: str) -> set[str] | None:
    """The registry ids the clause's last-named metric name may mean (a name two metrics share
    means either); None when the clause names none."""
    names = _names(clause)
    return names[-1][2] if names else None


def _named_after(clause: str, end: int) -> set[str] | None:
    """The metric a name (or a count word) right after a number gives it: "1,234 đơn",
    "1,250,000 đ quảng cáo". None when the number is not followed by one."""
    pos = end + len(clause[end:]) - len(clause[end:].lstrip())
    for rx, ids in _UNIT_WORDS:
        if rx.match(clause, pos):
            return ids
    for a, _b, ids in _names(clause):
        if a == pos:
            return ids
    return None


def _token_metrics(
    clause: str, toks: list[tuple[int, int, tuple[str, float, float, bool]]]
) -> list[set[str] | None]:
    """The metric each number of the clause is claimed as. "X và Y lần lượt là a và b": a is X's,
    b is Y's (one name for several numbers, or counts that differ: any of the names); else the
    name right after the number, else the last name before it."""
    out: list[set[str] | None] = []
    marker = _RESPECTIVELY.search(clause)
    seq = [ids for _a, _b, ids in _names(clause[: marker.start()])] if marker else []
    after = [i for i, (s, _e, _t) in enumerate(toks) if marker and s > marker.start()]
    for i, (s, e, _t) in enumerate(toks):
        if seq and i in after:
            if len(seq) == len(after):
                out.append(seq[after.index(i)])
            else:
                out.append(set().union(*seq))
            continue
        out.append(_named_after(clause, e) or _named_metric(clause[:s]))
    return out


def _named_windows(clause: str) -> set[str]:
    """Every period ("dd/mm – dd/mm") the clause names (a comparison names two)."""
    out = set()
    for m in _RANGE.finditer(clause):
        d1, m1, d2, m2 = (int(x) for x in m.groups())
        out.add(f"{d1:02d}/{m1:02d}-{d2:02d}/{m2:02d}")
    return out


def _mask_scopes(text: str, names: Iterable[str]) -> tuple[str, list[str]]:
    """Each scope name replaced by a numbered private-use mark (its digits are no claim)."""
    order: list[str] = []
    for n in sorted({n for n in names if n}, key=len, reverse=True):
        if n in text:
            text = text.replace(n, f" {_SCOPE_MARK}{chr(0xE100 + len(order))} ")
            order.append(n)
    return text, order


def _named_scopes(clause: str, order: list[str]) -> set[str]:
    """Every scope the clause names: each product name in it (two products in one clause: the
    value may be either's), else the shop when it says "cả shop"; empty when it names none."""
    named = {name for i, name in enumerate(order) if f"{_SCOPE_MARK}{chr(0xE100 + i)}" in clause}
    if named:
        return named
    return {SHOP_SCOPE} if _SHOP_WORDS.search(clause) else set()


def _tag_failure(
    value: float, tol: float, is_pct: bool, clause: str, metric: set[str] | None,
    tagged: list[Fact], order: list[str],
) -> str | None:  # fmt: skip
    """Which of metric / window / scope no value-matching given fact agrees with (Q133)."""
    cands = [f for f in tagged if f.pct == is_pct and abs(value - f.value) <= tol]
    if not cands:
        return None  # traced by an untagged value only: value alone, as before
    if metric is not None and all(f.metric is not None for f in cands):
        cands = [f for f in cands if f.metric in metric]
        if not cands:
            return "metric"
    windows = _named_windows(clause)
    if windows and all(f.window is not None for f in cands):
        cands = [f for f in cands if f.window in windows]
        if not cands:
            return "window"
    scopes = _named_scopes(clause, order)
    if scopes and all(f.scope is not None for f in cands):
        if not any(f.scope in scopes for f in cands):
            return "scope"
    return None


def numbers_check(
    text: str,
    facts: Facts | list[Facts],
    *,
    card_figures: list[float],
    scope_names: Iterable[str] = (),
) -> list[str]:
    """Failures: card figures, numbers / percentages not traced to a given value (`untraced`),
    and traced values whose clause names another metric, period or scope than every given
    value of that size (`metric:` / `window:` / `scope:`). `scope_names` are the product names
    the text may use; their own digits are never claims."""
    allf = facts if isinstance(facts, list) else [facts]
    plain = [v for f in allf for v in f.plain]
    pct = [v for f in allf for v in f.pct]
    tagged = [t for f in allf for t in f.tagged]
    body = "\n".join(text.splitlines()[1:])  # the first line is the restated question
    body, order = _mask_scopes(body, scope_names)
    fails: list[str] = []
    if _CARD_WORDS.search(body):
        fails.append("card_words")
    for clause in _clauses(body):
        toks = _tokens_at(clause)
        for (_s, _e, (raw, value, tol, is_pct)), metric in zip(
            toks, _token_metrics(clause, toks), strict=True
        ):
            if any(abs(value - c) <= max(tol, 0.5) for c in card_figures) and not is_pct:
                fails.append(f"card_figure:{raw}")
            elif not any(abs(value - v) <= tol for v in (pct if is_pct else plain)):
                fails.append(f"untraced:{raw}")
            elif bad := _tag_failure(value, tol, is_pct, clause, metric, tagged, order):
                fails.append(f"{bad}:{raw}")
    return fails


def _clauses(body: str) -> list[str]:
    """The body cut at ; , : . and line ends (not inside a number: 8,728,160 / 3.07)."""
    return _CLAUSE.split(body)


def _tokens_at(clause: str) -> list[tuple[int, int, tuple[str, float, float, bool]]]:
    """`_tokens` of one clause with each token's start and end offsets (dates blanked, offsets
    kept)."""
    blank = _DATE.sub(lambda m: " " * len(m.group(0)), clause)
    out = []
    for m in _NUM.finditer(blank):
        got = _tokens(m.group(0))
        if got:
            out.append((m.start(), m.end(), got[0]))
    return out


def facts_of_results(results: Iterable[Mapping[str, Any]]) -> Facts:
    """The tool loop's results as tagged facts: a `read_metric` value with its registry metric,
    period and scope; any other number in a result (stock, market price) by value only."""
    import json

    from juli_backend.services.metrics.registry import METRICS, Unit

    f = Facts()
    for r in results:
        if r.get("no_data") or r.get("error"):
            continue
        if "value" in r and r.get("metric"):
            win = r.get("window")
            scope = r.get("scope_key")
            try:
                v = float(r["value"])
            except (TypeError, ValueError):
                v = None
            if v is not None:
                unit = METRICS[r["metric"]].unit if r["metric"] in METRICS else None
                if unit in (Unit.ratio, Unit.pct_points):  # a share, or already in points
                    v = 100 * v if unit is Unit.ratio else v
                    f.add_pct(v, metric=str(r["metric"]), window=win, scope=scope)
                else:
                    f.plain += [v, abs(v)]
                    for x in {v, abs(v)}:
                        f.tagged.append(Fact(x, False, str(r["metric"]), win, scope))
            for day in r.get("per_day") or []:
                for _raw, value, _tol, is_pct in _tokens(str(day.get("value_vi") or "")):
                    (f.pct if is_pct else f.plain).extend([value, abs(value)])
            continue
        plain = {k: v for k, v in r.items() if k != "business_id"}
        for _raw, value, _tol, is_pct in _tokens(json.dumps(plain, ensure_ascii=False)):
            (f.pct if is_pct else f.plain).extend([value, abs(value)])
    return f
