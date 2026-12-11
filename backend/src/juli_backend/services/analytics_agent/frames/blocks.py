"""Block library (owner #125): the pieces a framed answer is assembled from.

A block builder reads ONLY the step-4 record (`contract.Step4`, through `View`) and returns a
`Block` (plain data: kind, title, columns, rows, lines) or None when step 4 handed nothing for
it (the block is left out). A field step 4 did not hand renders "—", never 0 and never a figure
computed here. Every rendered figure is handed to the frame's `SlotRules` with its role, so the
slot validator knows which numbers exist and what they are.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from juli_backend.services.analytics_agent import fmt, registry_reads, step4
from juli_backend.services.analytics_agent.frames.contract import Step4
from juli_backend.services.analytics_agent.frames.validator import SlotRules

NODATA = fmt.NODATA
#: owner #151: a value Juli cannot work out reads "—" (no "ước tính")
NOT_ESTIMABLE_VI = "—"
VOUCHER_KINDS = {
    "min_spend_voucher",
    "voucher",
    "voucher_cap",
    "follower_voucher",
    "review_voucher",
}
MAX_CARDS = 3  # owner #124 Q5


def show(metric: str, v: Any) -> str:
    """THE one call into the number format (the fmt track swaps the format inside `fmt`)."""
    return fmt.value(metric, None if v is None else float(v))


def signed(v: Any) -> str:
    if v is None:
        return NODATA
    x = float(v)
    return ("+" if x > 0 else "−" if x < 0 else "") + show("profit", abs(x))


def roas_cell(own: Any, shopee: Any) -> str:
    """F5 (#124 Q8): "ROAS 3,99 (Shopee: 5,81)" when the two differ."""
    if own is None:
        return NODATA
    s = show("roas", own)
    if shopee is None or show("roas", shopee) == s:
        return s
    return f"{s} (Shopee: {show('roas', shopee)})"


@dataclass
class Block:
    #: facts | per_order | by_group | options | campaigns | cards | steps | text | assumptions
    #: | slot
    kind: str
    title: str
    columns: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    note: str | None = None
    name: str = ""  # the library name
    #: per row of a `cards` block: the card it is (a draft_ref, or an open card's code), or None
    refs: list[str | None] = field(default_factory=list)
    #: #137 (6): the block is folded under this link ("Xem chi tiết"); None = shown
    fold: str | None = None

    def as_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"name": self.name, "kind": self.kind, "title": self.title}
        if self.columns:
            d["columns"] = self.columns
        if self.rows:
            d["rows"] = self.rows
        if self.lines:
            d["lines"] = self.lines
        if self.note:
            d["note"] = self.note
        if any(self.refs):
            d["refs"] = self.refs
        if self.fold:
            d["fold"] = self.fold
        return d

    def strings(self) -> list[str]:
        return (
            [self.title, *self.columns, *(c for r in self.rows for c in r), *self.lines]
            + ([self.note] if self.note else [])
            + ([self.fold] if self.fold else [])
        )


def render_text(blocks: list[Block]) -> str:
    """Plain text of a framed answer (the bank / a log)."""
    out: list[str] = []
    for b in blocks:
        if b.title:
            out.append(f"## {b.title}")
        if b.fold:
            out.append(f"[{b.fold}]")
        if b.rows:
            if any(b.columns):
                out.append(" | ".join(b.columns))
            out += [" | ".join(r) for r in b.rows]
        out += b.lines
        if b.note:
            out.append(f"({b.note})")
    return "\n".join(out)


# ------------------------------------------------------------------ the step-4 view


class View:
    """Read helpers over ONE `Step4` record. No I/O: everything comes from the record."""

    def __init__(self, rec: Step4) -> None:
        self.rec = rec
        self.rules = SlotRules()

    # events
    def answers(self) -> list[dict[str, Any]]:
        return [e for e in self.rec.events if e.get("type") == "data_answer"]

    def card_events(self) -> list[dict[str, Any]]:
        return [e for e in self.rec.events if e.get("type") == "card"]

    def meta(self) -> dict[str, Any]:
        for e in self.rec.events:
            if e.get("type") == "meta" or e.get("window_vi"):
                return e
        for rs in self.rec.tools.values():
            for r in rs:
                if isinstance(r, dict) and r.get("kỳ"):
                    return {"window_vi": r["kỳ"], "fresh_vi": r.get("số_liệu_đến")}
        return {}

    def window_label(self) -> str:
        return str(self.meta().get("window_vi") or "")

    def current_window(self) -> str:
        """The frame's own (current) window: the part before "so với"."""
        return self.window_label().split(" so với ")[0].strip()

    def plan_rows(self) -> list[dict[str, Any]]:
        for e in self.answers():
            rows = e.get("rows") or []
            if rows and any(r.get("lever") for r in rows):
                return list(rows)
        return []

    def levers(self) -> list[str]:
        out = [str(r.get("lever") or "") for r in self.plan_rows()]
        out += [str(c.get("kind") or "") for c in self.card_events()]
        out += [str(c.get("kind") or "") for c in self.rec.cards]
        out += [str(d.get("kind") or "") for d in self.rec.drafts]
        return [x for x in out if x]

    def campaign_rows(self) -> list[dict[str, Any]]:
        """Step 4's campaign rows: the advisor's `campaigns` tool, else a campaign answer."""
        for res in self.rec.tools.get("campaigns") or []:
            rows = res.get("chiến_dịch") if isinstance(res, dict) else None
            if rows:
                return list(rows)
        for e in self.answers():
            if "chiến dịch" in str(e.get("title_vi", "")).casefold():
                rows = [r for r in e.get("rows") or [] if "ROAS" in str(r.get("value_vi", ""))]
                if rows:
                    return rows
        return []

    def is_campaign_answer(self, e: dict[str, Any]) -> bool:
        return "chiến dịch" in str(e.get("title_vi", "")).casefold()

    def hand(self, b: Block) -> Block:
        self.rules.hand(*b.strings())
        return b


Builder = Callable[[View], Block | None]


# ------------------------------------------------------------------ shared blocks


def _short(name: str, n: int = 40) -> str:
    return name if len(name) <= n else name[: n - 1] + "…"


def _cells(row: dict[str, Any]) -> dict[str, str]:
    """A step-4 campaign row ("Lãi · ROAS 3.99 · hoà vốn 3.21", "chi 556,041 đ · GMV ...")."""
    value = str(row.get("value_vi") or "")
    detail = str(row.get("detail_vi") or "")
    roas = re.search(r"ROAS ([\d.,]+|chưa tính)", value)
    be = re.search(r"hoà vốn (.+)$", value)
    spend = re.search(r"chi ([\d.,]+\s?đ)", detail)
    gmv = re.search(r"GMV ([\d.,]+\s?đ)", detail)
    return {
        "name": str(row.get("label_vi") or ""),
        "verdict": value.split("·")[0].strip(),
        "roas": roas.group(1) if roas else NODATA,
        "be": be.group(1).strip() if be else NODATA,
        "spend": spend.group(1) if spend else NODATA,
        "gmv": gmv.group(1) if gmv else NODATA,
    }


def _ads(v: View) -> dict[str, Any]:
    return v.rec.figures("ads")


def _card_delta(card: dict[str, Any]) -> tuple[str, str | None, float | None]:
    """Δ lợi nhuận / ngày of a card event (its recommended version), else not estimable."""
    vers = card.get("versions") or []
    ver = next((x for x in vers if x.get("recommended")), vers[0] if vers else {})
    if not ver.get("estimable") or ver.get("profit_p50") is None:
        return NOT_ESTIMABLE_VI, str(ver.get("cost_text_vi") or "chưa đủ số liệu"), None
    days = ver.get("days") or 1
    d = float(ver["profit_p50"]) / days
    return signed(d), None, d


def ads_roas(v: View) -> Block | None:
    """Per campaign own-product ROAS vs break-even, Shopee's in brackets when different."""
    camps = _ads(v).get("campaigns") or []
    r = v.rules
    rows: list[list[str]] = []
    if camps:
        for c in camps:
            own, be = c.get("roas_own"), c.get("break_even_roas")
            verdict = (
                NODATA
                if own is None or be is None
                else "Trên hoà vốn"
                if own >= be
                else "Dưới hoà vốn"
            )
            name = str(c.get("name") or "")
            cell = roas_cell(own, c.get("roas_shopee"))
            be_cell = show("roas", be) + (
                f" ({c['break_even_scope']})"
                if be is not None and c.get("break_even_scope")
                else ""
            )
            r.entity(
                name, None if verdict == NODATA else "neg" if own < be else "pos", campaign=True
            )
            r.figure(cell, "roas")
            r.figure(show("roas", be), "break_even")
            rows.append(
                [
                    _short(name) + ("" if c.get("running", True) else " (đã dừng)"),
                    cell,
                    be_cell,
                    verdict,
                ]
            )
    else:
        for row in v.campaign_rows():
            c = _cells(row)
            r.entity(c["name"], "neg" if c["verdict"] == "Lỗ" else "pos", campaign=True)
            r.figure(c["roas"], "roas")
            r.figure(c["be"].split("(")[0], "break_even")
            rows.append([c["name"], c["roas"], c["be"], c["verdict"]])
    if not rows:
        return None
    r.metrics |= {"roas", "profit"}
    return v.hand(
        Block(
            "campaigns",
            "ROAS so với hoà vốn",
            ["Chiến dịch", "ROAS", "ROAS hoà vốn", ""],
            rows,
        )
    )


def ads_profit(v: View) -> Block | None:
    """Ads profit per campaign = own orders × (profit / order − CPA) (#121), as step 4 hands it."""
    camps = _ads(v).get("campaigns") or []
    r = v.rules
    rows: list[list[str]] = []
    if camps:
        for c in camps:
            ap = c.get("ads_profit")
            if ap is not None:
                r.entity(str(c.get("name") or ""), "neg" if ap < 0 else "pos", campaign=True)
                r.any_loss = r.any_loss or ap < 0
            spend = show("ads_spend", c.get("spend"))
            r.figure(spend, "spend")
            r.figure(show("gmv", c.get("gmv_own")), "gmv")
            r.figure(show("profit", c.get("cpa")), "cpa")
            rows.append(
                [
                    _short(str(c.get("name") or "")),
                    spend,
                    show("orders", c.get("own_orders")),
                    show("profit", c.get("profit_per_order")),
                    show("profit", c.get("cpa")),
                    signed(ap),
                ]
            )
        r.metrics |= {"spend", "orders", "cpa", "profit", "gmv"}
        return v.hand(
            Block(
                "campaigns",
                "Lợi nhuận quảng cáo từng chiến dịch",
                [
                    "Chiến dịch",
                    "Chi phí QC",
                    "Đơn SP chiến dịch",
                    "Lợi nhuận / đơn",
                    "CPA",
                    "Lợi nhuận QC",
                ],
                rows,
            )
        )
    for row in v.campaign_rows():
        c = _cells(row)
        r.figure(c["spend"], "spend")
        r.figure(c["gmv"], "gmv")
        rows.append([c["name"], c["spend"], c["gmv"], NODATA])
    if not rows:
        return None
    r.metrics |= {"spend", "gmv"}
    return v.hand(
        Block(
            "campaigns",
            "Chi phí và GMV từng chiến dịch",
            ["Chiến dịch", "Chi phí QC", "GMV", "Lợi nhuận QC"],
            rows,
        )
    )


def ads_changes(v: View) -> Block | None:
    """Changes with Δ lợi nhuận / ngày (engine), max 3; not estimable = the reason (#124 Q7)."""
    changes = _ads(v).get("changes") or []
    rows: list[list[str]] = []
    refs: list[str | None] = []
    lines: list[str] = []
    deltas: list[float] = []
    if changes:
        for ch in changes[:MAX_CARDS]:
            d = ch.get("delta_profit_per_day")
            title = str(ch.get("title_vi") or "")
            rows.append(
                [
                    title,
                    signed(d) if d is not None else NOT_ESTIMABLE_VI,
                    str(ch.get("status_vi") or "Nháp"),
                ]
            )
            refs.append(ch.get("draft_ref") or ch.get("card_code"))
            if d is None and ch.get("reason_vi"):
                lines.append(f"{_short(title)}: {ch['reason_vi']}")
            if d is not None:
                deltas.append(float(d))
    else:
        cards = {str(c.get("kind")): c for c in v.card_events()}
        for p in v.plan_rows()[:MAX_CARDS]:
            if not str(p.get("lever") or "").startswith("ads_"):
                continue
            status = "Đã có" if "Đã có thẻ" in str(p.get("value_vi")) else "Nháp"
            card = cards.pop(str(p.get("lever")), None) if status == "Nháp" else None
            if card is not None:
                d_txt, why, d = _card_delta(card)
                if d is not None:
                    deltas.append(d)
                if why:
                    lines.append(f"{p.get('label_vi')}: {why}")
            else:
                d_txt = NODATA
            rows.append([f"{p.get('label_vi')}", d_txt, status])
            refs.append(_ref(p, card))
        for c in cards.values():
            if not str(c.get("kind") or "").startswith("ads_") or len(rows) >= MAX_CARDS:
                continue
            d_txt, why, d = _card_delta(c)
            if d is not None:
                deltas.append(d)
            rows.append([str(c.get("kind_vi") or ""), d_txt, "Nháp"])
            refs.append(c.get("draft_ref"))
            if why:
                lines.append(f"{c.get('kind_vi')}: {why}")
    if not rows:
        return None
    if deltas:
        v.rules.profit_direction = "pos" if max(deltas) > 0 else "neg"
    v.rules.metrics.add("profit")
    return v.hand(
        Block(
            "cards",
            "Thay đổi đề xuất",
            ["Thẻ", "Δ lợi nhuận / ngày", "Trạng thái"],
            rows,
            lines,
            refs=refs,
        )
    )


def under_budget(v: View) -> Block | None:
    days: list[str] = []
    for c in _ads(v).get("campaigns") or []:
        for d in c.get("under_budget_days") or []:
            day = str(d.get("day") or "")
            dd = f"{day[8:10]}/{day[5:7]}" if len(day) >= 10 else day
            name = _short(str(c.get("name") or ""), 30)
            spend, budget = show("ads_spend", d.get("spend")), show("ads_spend", d.get("budget"))
            days.append(f"{name} · {dd}: chi {spend} / ngân sách {budget}")
    if not days:
        for res in v.rec.tools.get("idle_budget_days") or []:
            for d in (res.get("ngày") or []) if isinstance(res, dict) else []:
                days.append(f"{d.get('ngày')}: chi {d.get('chi')} / ngân sách {d.get('ngân_sách')}")
    if not days:
        return None
    v.rules.metrics |= {"spend"}
    return v.hand(Block("text", "Ngày chi dưới ngân sách", lines=days))


def _losing(c: dict[str, Any]) -> bool:
    """Below break-even by step 4's figures: the ads profit, else own ROAS vs break-even."""
    if c.get("ads_profit") is not None:
        return float(c["ads_profit"]) < 0
    own, be = c.get("roas_own"), c.get("break_even_roas")
    return own is not None and be is not None and float(own) < float(be)


def recommendation(v: View) -> Block | None:
    """Step 4's first action (its order), else what the figures say (code)."""
    plan = v.plan_rows()
    lines: list[str] = []
    if plan:
        lines.append(f"Juli gợi ý: {str(plan[0].get('label_vi')).split('. ', 1)[-1]}.")
        if plan[0].get("detail_vi"):
            lines.append(str(plan[0]["detail_vi"]))
    else:
        camps = _ads(v).get("campaigns") or []
        losers = [str(c.get("name")) for c in camps if c.get("running", True) and _losing(c)]
        if not camps:
            losers = [_cells(r)["name"] for r in v.campaign_rows() if _cells(r)["verdict"] == "Lỗ"]
        if losers:
            lines.append("Chiến dịch dưới hoà vốn: " + ", ".join(losers) + ".")
        elif camps or v.campaign_rows():
            lines.append("Không chiến dịch nào dưới hoà vốn.")
    if not lines:
        return None
    return v.hand(Block("text", "Juli gợi ý", lines=lines))


def assumptions(v: View) -> Block | None:
    lines: list[str] = []
    m = v.meta()
    if m.get("window_vi"):
        lines.append(f"Kỳ: {m['window_vi']}." + (f" {m['fresh_vi']}." if m.get("fresh_vi") else ""))
    for fr in ("ads", "voucher_plan"):
        f = v.rec.figures(fr)
        if f.get("known_cost_vi"):
            lines.append(f"Chi phí đã biết: {f['known_cost_vi']}.")
        lines += [str(x) for x in f.get("assumptions_vi") or []]
    if m.get("sale_vi"):
        lines.append(f"{m['sale_vi']}.")
    if not lines:
        return None
    return v.hand(Block("assumptions", "Giả định", lines=lines))


def sale_days(v: View) -> Block | None:
    sale = v.meta().get("sale_vi")
    if not sale:
        return None
    return v.hand(Block("text", "Ngày sale trong kỳ", lines=[str(sale)]))


# ------------------------------------------------------------------ voucher plan


def _vp(v: View) -> dict[str, Any]:
    return v.rec.figures("voucher_plan")


def voucher_facts(v: View) -> Block | None:
    """Orders, AOV, share of orders at each minimum, margin (D2); else step 4's week summary."""
    f = _vp(v)
    r = v.rules
    rows: list[list[str]] = []
    if f:
        rows.append(["Đơn", show("orders", f.get("orders"))])
        rows.append(["AOV", show("aov", f.get("aov"))])
        for t in f.get("thresholds") or []:
            rows.append(
                [
                    f"Đơn từ {show('gmv', t.get('min_spend'))} trở lên",
                    show("margin", t.get("share_at_or_above")),
                ]
            )
        rows.append(["Lợi nhuận sau phí (trước quảng cáo)", show("margin", f.get("margin_rate"))])
        if f.get("voucher_orders") is not None:
            rows.append(["Đơn đã dùng voucher shop", show("orders", f.get("voucher_orders"))])
            rows.append(["Chi phí voucher shop đã chịu", show("cost", f.get("voucher_cost"))])
        r.metrics |= {"orders", "aov", "margin", "voucher", "profit"}
    else:
        for res in v.rec.tools.get("week_summary") or []:
            for row in (res.get("dòng") or []) if isinstance(res, dict) else []:
                name = str(row.get("chỉ_số") or "")
                if name.casefold() in ("đơn", "gmv", "aov", "lợi nhuận"):
                    rows.append([name, str(row.get("tuần_này") or NODATA)])
        r.metrics |= {"orders", "gmv", "aov", "profit"}
    if not rows:
        return None
    return v.hand(Block("facts", "Số liệu shop", ["", ""], rows))


def voucher_cost(v: View) -> Block | None:
    f = _vp(v)
    if not f:
        return None
    lines = [f"Phí sàn tính trên số tiền khách trả: {show('margin', f.get('fee_rate'))}."]
    for t in f.get("thresholds") or []:
        lines.append(
            f"Phương án {t.get('option')}: giảm {show('gmv', t.get('discount'))} "
            f"cho đơn từ {show('gmv', t.get('min_spend'))}."
        )
    v.rules.metrics |= {"fee", "voucher"}
    return v.hand(Block("text", "Chi phí voucher tính thế nào", lines=lines))


def voucher_per_order(v: View) -> Block | None:
    th = _vp(v).get("thresholds") or []
    if not th:
        return None
    rows = [
        [
            f"{t.get('option')}: đơn {show('gmv', t.get('min_spend'))}",
            show("profit", t.get("profit_per_order_without")),
            show("profit", t.get("profit_per_order_with")),
        ]
        for t in th
    ]
    v.rules.metrics.add("profit")
    return v.hand(
        Block(
            "per_order",
            "Lợi nhuận một đơn đúng mức tối thiểu",
            ["Đơn", "Không voucher", "Có voucher"],
            rows,
        )
    )


GROUP_VI = {
    "above": "Đã trên mức tối thiểu",
    "moving_up": "Tăng giỏ lên mức tối thiểu",
    "new": "Đơn mới",
}


def voucher_groups(v: View) -> Block | None:
    groups = _vp(v).get("groups") or []
    if not groups:
        return None
    rows = []
    for g in groups:
        be = g.get("break_even_orders")
        orders = show("orders", g.get("orders"))
        if be is not None:
            v.rules.figure(show("orders", be), "break_even")
            orders = f"{show('orders', be)} (để hoà vốn)"
        rows.append(
            [
                str(g.get("option") or ""),
                GROUP_VI.get(str(g.get("group")), NODATA),
                orders,
                signed(g.get("delta_profit")),
            ]
        )
    v.rules.metrics |= {"orders", "profit"}
    return v.hand(
        Block(
            "by_group",
            "Tổng lợi nhuận theo nhóm đơn",
            ["PA", "Nhóm", "Đơn", "Δ lợi nhuận"],
            rows,
        )
    )


def voucher_options(v: View) -> Block | None:
    """One card, its versions (#124 Q5): Δ lợi nhuận from the engine, else the reason."""
    rows: list[list[str]] = []
    deltas: list[float] = []
    opts = _vp(v).get("options") or []
    if opts:
        for o in opts:
            d = o.get("delta_profit")
            setup = (
                f"Giảm {show('gmv', o.get('discount'))}, đơn từ {show('gmv', o.get('min_spend'))}"
            )
            if d is None:
                rows.append(
                    [
                        f"Phiên bản {o.get('option')}",
                        setup,
                        NOT_ESTIMABLE_VI,
                        str(o.get("reason_vi") or ""),
                    ]
                )
                continue
            deltas.append(float(d))
            rng = (
                f"{signed(o.get('low'))} … {signed(o.get('high'))}"
                if o.get("low") is not None
                else ""
            )
            rows.append([f"Phiên bản {o.get('option')}", setup, signed(d), rng])
    else:
        for c in v.card_events():
            if c.get("kind") not in VOUCHER_KINDS:
                continue
            for ver in c.get("versions") or []:
                p = ver.get("profit_p50")
                if ver.get("estimable") and p is not None:
                    deltas.append(float(p))
                    rows.append(
                        [
                            str(ver.get("label_vi") or ""),
                            f"Δ lợi nhuận {signed(p)} / {ver.get('days')} ngày",
                            str(ver.get("cost_text_vi") or ""),
                        ]
                    )
                else:
                    rows.append(
                        [
                            str(ver.get("label_vi") or ""),
                            NOT_ESTIMABLE_VI,
                            str(ver.get("cost_text_vi") or ""),
                        ]
                    )
        for p in v.plan_rows():
            if p.get("lever") in VOUCHER_KINDS:
                rows.append(
                    [str(p.get("label_vi")), str(p.get("value_vi")), str(p.get("detail_vi") or "")]
                )
        for d in v.rec.drafts:
            if d.get("kind") in VOUCHER_KINDS and d.get("status") == "none":
                rows.append(["Voucher", "Juli chưa tạo được thẻ nháp", ""])
    if not rows:
        return None
    if deltas:
        v.rules.profit_direction = "pos" if max(deltas) > 0 else "neg"
    v.rules.metrics |= {"profit", "voucher"}
    return v.hand(Block("options", "Phương án (1 thẻ, các phiên bản)", [], rows))


# ------------------------------------------------------------------ voucher analysis (past runs)


def voucher_runs(v: View) -> Block | None:
    f = v.rec.figures("voucher_analysis")
    runs = list(f.get("runs") or [])
    if not runs:
        return None
    rows = []
    for x in [*runs, *([f["total"]] if f.get("total") else [])]:
        s, e = str(x.get("start") or ""), str(x.get("end") or "")
        when = f"{s[8:10]}/{s[5:7]}–{e[8:10]}/{e[5:7]}" if len(s) >= 10 and len(e) >= 10 else ""
        rows.append(
            [
                str(x.get("name") or "Tổng"),
                when,
                show("orders", x.get("uses")),
                show("orders", x.get("orders")),
                show("gmv", x.get("gmv")),
                show("cost", x.get("cost")),
                signed(x.get("profit")),
            ]
        )
        if x.get("profit") is not None and x["profit"] < 0:
            v.rules.any_loss = True
    v.rules.metrics |= {"voucher", "orders", "gmv", "profit"}
    profits = [x["profit"] for x in runs if x.get("profit") is not None]
    if profits:
        v.rules.profit_direction = "pos" if max(profits) > 0 else "neg"
    return v.hand(
        Block(
            "by_group",
            "Các lần chạy voucher",
            ["Voucher", "Ngày", "Lượt dùng", "Đơn", "GMV", "Chi phí", "Δ lợi nhuận"],
            rows,
        )
    )


# ------------------------------------------------------------------ comparison


def _chain_rows(v: View) -> list[tuple[str, str, str, str, Any, Any, str]]:
    """(label, before, now, change, before_raw, now_raw, metric) from the chains, else path."""
    out = []
    labels = v.rec.labels
    for c in v.rec.chains:
        m = c.get("metric") or ""
        if c.get("stop_reason") == "data_missing":  # no figure to trust (as `path`)
            continue
        for i, f in enumerate(c.get("findings") or []):
            if i and f.get("contribution_pct") is None:  # a check, not a part (as `path`)
                continue
            from juli_backend.services.analytics_agent import facts

            fm = facts._metric_of(f, m)
            out.append(
                (
                    (labels.metric(m) if labels else m) if i == 0 else str(f.get("node_vi") or ""),
                    show(fm, f.get("before")),
                    show(fm, f.get("now")),
                    fmt.delta(fm, f.get("now"), f.get("before"))["text_vi"],
                    f.get("before"),
                    f.get("now"),
                    fm,
                )
            )
    if out:
        return out
    for e in v.rec.events:
        if e.get("type") == "path":
            for s in e.get("steps") or []:
                out.append(
                    (
                        str(s.get("label_vi")),
                        NODATA,
                        str(s.get("value_vi")),
                        str((s.get("delta") or {}).get("text_vi") or ""),
                        None,
                        None,
                        "",
                    )
                )
    for e in v.answers():
        if e.get("before_vi") is not None or e.get("delta"):
            out.append(
                (
                    str(e.get("title_vi") or ""),
                    str(e.get("before_vi") or NODATA),
                    str(e.get("value_vi") or e.get("value") or NODATA),
                    str((e.get("delta") or {}).get("text_vi") or ""),
                    e.get("before"),
                    e.get("value_raw"),
                    "",
                )
            )
    return out


def _pairs(v: View, rows: list[tuple[str, str, str, str, Any, Any, str]]) -> None:
    from juli_backend.services.analytics_agent.frames.validator import _NUM, values_of

    for _, before, now, _, *_ in rows:
        b = [x for t in _NUM.findall(before) for x in values_of(t)]
        n = [x for t in _NUM.findall(now) for x in values_of(t)]
        for x in b:
            for y in n:
                v.rules.pairs.add((x, y))


def headline(v: View) -> Block | None:
    rows = _chain_rows(v)
    f = v.rec.figures("comparison")
    if f.get("headline"):
        rows = [
            (
                str(h.get("label_vi")),
                show(h.get("metric", ""), h.get("before")),
                show(h.get("metric", ""), h.get("now")),
                fmt.delta(h.get("metric", ""), h.get("now"), h.get("before"))["text_vi"],
                h.get("before"),
                h.get("now"),
                h.get("metric", ""),
            )
            for h in f["headline"]
        ]
    if not rows:
        return None
    head = rows[:1] if v.rec.chains or f.get("headline") is None else rows
    _pairs(v, head)
    return v.hand(
        Block(
            "facts", "Hai kỳ", ["", "Kỳ trước", "Kỳ này", "Thay đổi"], [list(r[:4]) for r in head]
        )
    )


def drivers(v: View) -> Block | None:
    rows = _chain_rows(v)[1:5]
    f = v.rec.figures("comparison")
    if f.get("drivers"):
        rows = [
            (
                str(h.get("label_vi")),
                show(h.get("metric", ""), h.get("before")),
                show(h.get("metric", ""), h.get("now")),
                fmt.delta(h.get("metric", ""), h.get("now"), h.get("before"))["text_vi"],
                h.get("before"),
                h.get("now"),
                h.get("metric", ""),
            )
            for h in f["drivers"]
        ]
    if not rows:
        return None
    _pairs(v, rows)
    return v.hand(
        Block(
            "steps",
            "Phần thay đổi chính",
            ["", "Kỳ trước", "Kỳ này", "Thay đổi"],
            [list(r[:4]) for r in rows],
        )
    )


# ------------------------------------------------------------------ next steps


def next_steps(v: View) -> Block | None:
    """Top 3 actions of step 4 (its order), each one line + its card (Δ lợi nhuận / ngày)."""
    cards = {str(c.get("kind")): c for c in v.card_events()}
    rows: list[list[str]] = []
    refs: list[str | None] = []
    for p in v.plan_rows()[:MAX_CARDS]:
        card = cards.get(str(p.get("lever")))
        d_txt = _card_delta(card)[0] if card else NODATA
        rows.append([str(p.get("label_vi") or ""), str(p.get("value_vi") or ""), d_txt])
        refs.append(_ref(p, card))
    if not rows:
        for c in v.card_events()[:MAX_CARDS]:
            rows.append(
                [str(c.get("title_vi") or c.get("kind_vi") or ""), "Thẻ nháp", _card_delta(c)[0]]
            )
            refs.append(c.get("draft_ref"))
    if not rows:
        return None
    v.rules.metrics.add("profit")
    return v.hand(
        Block("cards", "Việc nên làm", ["Việc", "Thẻ", "Δ lợi nhuận / ngày"], rows, refs=refs)
    )


# ------------------------------------------------------------------ generic


def data(v: View) -> Block | None:
    """Every data answer step 4 produced, as it produced it."""
    rows: list[list[str]] = []
    for e in v.answers():
        if e.get("rows"):
            camp = v.is_campaign_answer(e)
            for r in e["rows"]:
                rows.append([str(r.get(k) or "") for k in ("label_vi", "value_vi", "detail_vi")])
                if camp and r.get("label_vi") and not r.get("ads_line"):
                    v.rules.entity(
                        str(r["label_vi"]),
                        "neg" if str(r.get("value_vi", "")).startswith("Lỗ") else "pos",
                        campaign=True,
                    )
        elif e.get("value") is not None or e.get("value_vi"):
            rows.append(
                [
                    str(e.get("title_vi") or ""),
                    str(e.get("value_vi") or e.get("value") or NODATA),
                    str(e.get("before_vi") or ""),
                ]
            )
    if not rows:
        return None
    titles = [str(e.get("title_vi") or "") for e in v.answers()]
    return v.hand(
        Block("facts", titles[0] if len(set(titles)) == 1 else "Số liệu", ["", "", ""], rows)
    )


def cards(v: View) -> Block | None:
    shown = v.card_events()[:MAX_CARDS]
    rows = [
        [str(c.get("title_vi") or c.get("kind_vi") or ""), _card_delta(c)[0], "Nháp"] for c in shown
    ]
    if not rows:
        return None
    v.rules.metrics.add("profit")
    return v.hand(
        Block(
            "cards",
            "Thẻ",
            ["Thẻ", "Δ lợi nhuận / ngày", "Trạng thái"],
            rows,
            refs=[c.get("draft_ref") for c in shown],
        )
    )


# ------------------------------------------------------------------ #137: lead-first layout
#
# The approved mock (30/11): the lead (verdict + one action + its value) first, ONE headed table
# with only the columns the verdict rests on, the details folded, the cards, and one assumptions
# line only when there is one. No numbered titles, no formula footnotes, no empty block.

DETAIL_VI = "Xem chi tiết"
HOW_VI = "Xem cách tính"


def short_name(name: str) -> str:
    """A campaign's code part ("QC/01 – Bán chạy" -> "QC/01"), else the name (shortened)."""
    head = re.split(r"\s[–—-]\s", name, maxsplit=1)[0].strip()
    if head and head != name and (re.search(r"[\d/]", head) or len(head) <= 12):
        return head
    return _short(name, 30)


_NUMBERED = re.compile(r"^\d+\.\s+")


def unnumbered(label: Any) -> str:
    """ "1. Tên sản phẩm" -> "Tên sản phẩm" (#137 5: no numbered titles)."""
    return _NUMBERED.sub("", str(label or ""))


def count(v: Any) -> str:
    return fmt.count(None if v is None else float(v))


def drop_empty_columns(
    columns: list[str], rows: list[list[str]], keep: int = 1
) -> tuple[list[str], list[list[str]]]:
    """#137 (8): a column whose every cell is "—" (or empty) is left out; the first `keep`
    columns (the row's name) always stay."""
    if not rows:
        return columns, rows
    width = max(len(columns), *(len(r) for r in rows))
    live = [
        i
        for i in range(width)
        if i < keep or any((r[i] if i < len(r) else "").strip() not in ("", NODATA) for r in rows)
    ]
    cols = [columns[i] if i < len(columns) else "" for i in live]
    return cols, [[r[i] if i < len(r) else "" for i in live] for r in rows]


def _running(v: View) -> list[dict[str, Any]]:
    return [c for c in _ads(v).get("campaigns") or [] if c.get("running", True) is not False]


def ads_main(v: View) -> Block | None:
    """The one table of the ads answer: ROAS vs hoà vốn and the profit after ads per campaign."""
    camps = _ads(v).get("campaigns") or []
    if not camps:
        b = ads_roas(v)
        if b is not None:
            b.title, b.columns = "", ["Chiến dịch", "ROAS", "Hoà vốn", "Kết quả"]
        return b
    r = v.rules
    rows: list[list[str]] = []
    for c in camps:
        own, be, ap = c.get("roas_own"), c.get("break_even_roas"), c.get("ads_profit")
        name = str(c.get("name") or "")
        verdict = None if own is None or be is None else ("neg" if own < be else "pos")
        if ap is not None:
            verdict = "neg" if ap < 0 else "pos"
        r.entity(name, verdict, campaign=True)
        r.entity(short_name(name), verdict, campaign=True)
        r.any_loss = r.any_loss or verdict == "neg"
        cell = roas_cell(own, c.get("roas_shopee"))
        r.figure(cell, "roas")
        r.figure(show("roas", be), "break_even")
        r.figure(signed(ap), "profit")
        rows.append(
            [
                _short(name) + ("" if c.get("running", True) is not False else " (đã dừng)"),
                cell,
                show("roas", be),
                signed(ap),
            ]
        )
    cols, rows = drop_empty_columns(["Chiến dịch", "ROAS", "Hoà vốn", "Lãi sau QC"], rows)
    r.metrics |= {"roas", "profit"}
    return v.hand(Block("campaigns", "", cols, rows))


def _budget_days(v: View) -> list[tuple[str, str]]:
    """(campaign short name, "28/11: chi 5,890 đ / ngân sách 100,000 đ") per under-budget day."""
    out: list[tuple[str, str]] = []
    for c in _running(v):
        for d in c.get("under_budget_days") or []:
            day = str(d.get("day") or "")
            dd = f"{day[8:10]}/{day[5:7]}" if len(day) >= 10 else day
            spend, budget = show("ads_spend", d.get("spend")), show("ads_spend", d.get("budget"))
            out.append(
                (short_name(str(c.get("name") or "")), f"{dd}: chi {spend} / ngân sách {budget}")
            )
    if not out:  # the advisor's idle-budget tool (no `ads` figures)
        for res in v.rec.tools.get("idle_budget_days") or []:
            for d in (res.get("ngày") or []) if isinstance(res, dict) else []:
                out.append(
                    (
                        "Quảng cáo",
                        f"{d.get('ngày')}: chi {d.get('chi')} / ngân sách {d.get('ngân_sách')}",
                    )
                )
    return out


def _ads_cost_lines(v: View) -> list[tuple[str, Any]]:
    """(label, spend) of the ads lines outside the campaigns and of the shop's ads cost."""
    f = _ads(v)
    out = [(str(x["label_vi"]), x.get("spend")) for x in f.get("lines") or []]
    if "total_spend" in f:
        out.append((step4.ADS_TOTAL_VI, f.get("total_spend")))
    return out


def _shop_ads_sentence(v: View) -> list[str]:
    """The Shop+ line's spend as one sentence of the lead, when it spent in the window."""
    shop = step4.AD_LINE_VI["ads_shop"]
    return [
        f"{shop} chi {show('ads_spend', value)}."
        for label, value in _ads_cost_lines(v)
        if label == shop and value
    ]


def ads_detail(v: View) -> Block | None:
    """Folded: spend, own orders (1 decimal), profit / order, CPA per campaign; idle days."""
    camps = _ads(v).get("campaigns") or []
    rows: list[list[str]] = []
    r = v.rules
    for c in camps:
        spend = show("ads_spend", c.get("spend"))
        r.figure(spend, "spend")
        r.figure(show("profit", c.get("cpa")), "cpa")
        rows.append(
            [
                short_name(str(c.get("name") or "")),
                spend,
                count(c.get("own_orders")),
                show("profit", c.get("profit_per_order")),
                show("profit", c.get("cpa")),
            ]
        )
    if camps:  # the ads cost outside the campaigns, then the shop's ads cost: they add up
        for label, value in _ads_cost_lines(v):
            r.figure(show("ads_spend", value), "spend")
            rows.append([label, show("ads_spend", value), NODATA, NODATA, NODATA])
    cols, rows = drop_empty_columns(["Chiến dịch", "Chi phí", "Đơn", "Lợi nhuận/đơn", "CPA"], rows)
    lines = [f"{n} ngày {txt}." for n, txt in _budget_days(v)]
    if not camps:
        for row in v.campaign_rows():
            c2 = _cells(row)
            rows.append([c2["name"], c2["spend"], c2["gmv"]])
        cols = ["Chiến dịch", "Chi phí", "GMV"]
    if not rows and not lines:
        return None
    if len(cols) <= 1:
        cols, rows = [], []
    r.metrics |= {"spend", "orders", "cpa", "profit", "gmv"}
    return v.hand(Block("campaigns", "", cols, rows, lines, fold=DETAIL_VI))


def _change_rows(v: View) -> tuple[list[list[str]], list[str | None], list[str]]:
    b = ads_changes(v)
    if b is None:
        return [], [], []
    return b.rows, b.refs, b.lines


def ads_cards(v: View) -> Block | None:
    """The cards behind the recommended changes: title · Δ lợi nhuận / ngày · status."""
    b = ads_changes(v)
    if b is None:
        return None
    b.title = ""
    b.rows = [
        [
            unnumbered(t) + (f" · {ref}" if ref and str(ref).startswith("JC-") else ""),
            f"Δ lợi nhuận {d}/ngày" if d not in (NOT_ESTIMABLE_VI, NODATA) else d,
            s,
        ]
        for (t, d, s), ref in zip(b.rows, b.refs or [None] * len(b.rows), strict=False)
    ]
    b.lines = [unnumbered(x) for x in b.lines]
    return v.hand(b)


def assumption_line(v: View) -> Block | None:
    """#137 (3/6): ONE assumptions line, only when step 4 handed one (never the window or the sale
    days: the header shows them)."""
    parts: list[str] = []
    for fr in ("voucher_plan", "ads"):
        parts += [str(x).rstrip(".") for x in v.rec.figures(fr).get("assumptions_vi") or [] if x]
    parts = list(dict.fromkeys(p for p in parts if p.strip()))
    if not parts:
        return None
    return v.hand(Block("assumptions", "", lines=["; ".join(parts) + "."]))


def ads_lead(v: View) -> str | None:
    """Verdict, the profit after ads per campaign, the budget reading, the first change."""
    camps = _running(v)
    if not camps:
        return _ads_lead_rows(v)
    known = [
        c
        for c in camps
        if c.get("ads_profit") is not None
        or (c.get("roas_own") is not None and c.get("break_even_roas") is not None)
    ]
    losers = [c for c in known if _losing(c)]
    winners = [c for c in known if not _losing(c)]
    out: list[str] = []
    n = len(camps)
    if known and not losers:
        out.append(
            f"{short_name(str(camps[0].get('name')))} đang lãi."
            if n == 1
            else ("Cả hai" if n == 2 else f"Cả {n}") + " chiến dịch đang lãi."
            if len(winners) == n
            else ", ".join(short_name(str(c.get("name"))) for c in winners) + " đang lãi."
        )
    elif losers:
        out.append(
            ", ".join(short_name(str(c.get("name"))) for c in losers)
            + " đang lỗ sau quảng cáo"
            + (
                "; " + ", ".join(short_name(str(c.get("name"))) for c in winners) + " đang lãi."
                if winners
                else "."
            )
        )
    profits = [
        f"{short_name(str(c.get('name')))} {'lỗ' if c['ads_profit'] < 0 else 'lãi'} "
        f"{show('profit', abs(float(c['ads_profit'])))}"
        for c in camps
        if c.get("ads_profit") is not None
    ]
    if profits:
        out.append(" và ".join(profits) + " sau quảng cáo.")
    elif known:
        out.append(
            "; ".join(
                f"{short_name(str(c.get('name')))} ROAS {show('roas', c.get('roas_own'))}, "
                f"hoà vốn {show('roas', c.get('break_even_roas'))}"
                for c in known
            )
            + "."
        )
    out += _shop_ads_sentence(v)
    idle = list(dict.fromkeys(n for n, _ in _budget_days(v)))
    if idle:
        out.append(
            ", ".join(idle) + " chưa tiêu hết ngân sách, nên tăng ngân sách lúc này chưa giúp được."
        )
    first = next(iter(_ads(v).get("changes") or []), None)
    if first is not None and first.get("title_vi"):
        d = first.get("delta_profit_per_day")
        val = f" (Δ lợi nhuận {signed(d)}/ngày)" if d is not None else ""
        out.append(f"Nên làm trước: {unnumbered(first['title_vi'])}{val}.")
    elif act := _first_action(v):
        out.append(act)
    return " ".join(out) or None


def _first_action(v: View) -> str | None:
    plan = v.plan_rows()
    if not plan:
        return None
    return f"Nên làm trước: {unnumbered(plan[0].get('label_vi'))}."


def _ads_lead_rows(v: View) -> str | None:
    """The lead from step 4's campaign rows (no `ads` figures): the verdict per campaign."""
    rows = [_cells(r) for r in v.campaign_rows()]
    if not rows:
        return None
    losers = [c["name"] for c in rows if c["verdict"] == "Lỗ"]
    winners = [c["name"] for c in rows if c["verdict"] == "Lãi"]
    out: list[str] = []
    if losers:
        out.append(
            ", ".join(short_name(n) for n in losers)
            + " dưới hoà vốn"
            + (
                "; " + ", ".join(short_name(n) for n in winners) + " trên hoà vốn."
                if winners
                else "."
            )
        )
    elif winners:
        out.append(
            (
                "Cả hai"
                if len(winners) == 2 == len(rows)
                else ", ".join(short_name(n) for n in winners)
            )
            + (" chiến dịch" if len(winners) == 2 == len(rows) else "")
            + " trên hoà vốn."
        )
    out += _shop_ads_sentence(v)
    if act := _first_action(v):
        out.append(act)
    return " ".join(out) or None


# ------------------------------------------------------------------ the whole ads


def ads_total_main(v: View) -> Block | None:
    """The whole ads in the window and the window before: spend, ads GMV, ROAS, profit after
    ads. No ROAS hoà vốn: lãi / lỗ is read from the profit alone (the answer's lead)."""
    f = v.rec.figures("ads_total")
    now = f.get("now")
    if not now:
        return None
    before = f.get("before")
    rows: list[list[str]] = []
    for key, metric, label in step4.ADS_PERIOD_ROWS:
        a, b = now.get(key), (before or {}).get(key)
        role = {"spend": "spend", "gmv": "gmv", "roas": "roas"}.get(key, "profit")
        v.rules.figure(show(metric, a), role)
        v.rules.figure(show(metric, b), role)
        change = "" if before is None else fmt.delta(metric, a, b)["text_vi"]
        rows.append([label, show(metric, a), show(metric, b) if before else NODATA, change])
    cols, rows = drop_empty_columns(["", "Kỳ này", "Kỳ trước", "Thay đổi"], rows)
    v.rules.metrics |= {"spend", "gmv", "roas", "profit"}
    return v.hand(Block("facts", "", cols, rows))


# ------------------------------------------------------------------ voucher plan (#137 7)


def _opt_name(o: dict[str, Any]) -> str:
    return (
        f"giảm {fmt.short_money(o.get('discount'))}, đơn từ {fmt.short_money(o.get('min_spend'))}"
    )


def _new_group(v: View, option: str) -> dict[str, Any]:
    return next(
        (
            g
            for g in _vp(v).get("groups") or []
            if g.get("option") == option and g.get("group") == "new"
        ),
        {},
    )


def _week_vi(v: View) -> str:
    pw = _vp(v).get("plan_window") or {}
    days = None
    try:
        from datetime import date as _d

        days = (_d.fromisoformat(pw["end"]) - _d.fromisoformat(pw["start"])).days + 1
    except (KeyError, TypeError, ValueError):
        days = None
    return "tuần" if days in (None, 7) else f"{days} ngày"


def _vp_options(v: View) -> list[dict[str, Any]]:
    opts = list(_vp(v).get("options") or [])
    if opts:
        return opts
    out = []
    for c in v.card_events():
        if c.get("kind") not in VOUCHER_KINDS:
            continue
        for i, ver in enumerate(c.get("versions") or []):
            inp = ver.get("inputs") or {}
            p = ver.get("profit_p50")
            out.append(
                {
                    "option": chr(ord("A") + i),
                    "discount": inp.get("value"),
                    "min_spend": inp.get("min_spend"),
                    "delta_profit": p if ver.get("estimable") and p is not None else None,
                    "days": ver.get("days"),
                    "reason_vi": ver.get("cost_text_vi"),
                }
            )
        break
    return out


def vp_options(v: View) -> Block | None:
    """One table: per option, the share of orders at the minimum, profit / order with the
    voucher, Δ lợi nhuận over the plan window (the engine's), "—" when not estimable."""
    opts = _vp_options(v)
    if not opts:
        return None  # the lead says plainly that no option could be priced
    th = {t.get("option"): t for t in _vp(v).get("thresholds") or []}
    rows: list[list[str]] = []
    deltas: list[float] = []
    for o in opts:
        t = th.get(o.get("option")) or {}
        d = o.get("delta_profit")
        if d is not None:
            deltas.append(float(d))
        rows.append(
            [
                f"{o.get('option')} · {_opt_name(o)}",
                show("margin", t.get("share_at_or_above")),
                show("profit", t.get("profit_per_order_with")),
                signed(d),
            ]
        )
    span = _week_vi(v)
    cols, rows = drop_empty_columns(
        ["Phương án", "Đơn đạt mức", "Lãi/đơn có voucher", f"Δ lợi nhuận {span}"], rows
    )
    lines = [
        f"Phương án {o.get('option')}: chưa có Δ lợi nhuận, {o['reason_vi']}"
        if not str(o["reason_vi"]).startswith(NOT_ESTIMABLE_VI)
        else f"Phương án {o.get('option')}: {o['reason_vi']}"
        for o in opts
        if o.get("delta_profit") is None and o.get("reason_vi")
    ]
    if deltas:
        v.rules.profit_direction = "pos" if max(deltas) > 0 else "neg"
    v.rules.metrics |= {"profit", "voucher", "orders"}
    return v.hand(Block("options", "", cols, rows, lines[:2]))


def vp_groups(v: View) -> Block | None:
    """Folded "Xem cách tính": per group of orders, what one order of it does, per option."""
    th = list(_vp(v).get("thresholds") or [])
    if not th:
        return None
    names = [str(t.get("option")) for t in th]
    above, moving, new = [], [], []
    for t in th:
        w0, w1 = t.get("profit_per_order_without"), t.get("profit_per_order_with")
        cost = t.get("cost_per_order_above")
        above.append(f"{signed(cost)}/đơn" if cost is not None else NODATA)
        need = t.get("break_even_added_basket")  # step 4's; never computed here
        moving.append(f"lãi khi thêm ≥ {show('gmv', need)}" if need is not None else NODATA)
        new.append(f"{signed(w1)}/đơn" if w1 is not None and w0 is not None else NODATA)
    rows = [
        ["Đơn vốn đã đạt mức (chỉ mất phần giảm)", *above],
        ["Khách mua thêm để đạt mức", *moving],
        ["Khách mới vì voucher", *new],
    ]
    rows = [r for r in rows if any(c != NODATA for c in r[1:])]
    if not rows:
        return None
    v.rules.metrics |= {"profit", "orders", "gmv"}
    return v.hand(Block("by_group", "", ["Nhóm đơn", *names], rows, fold=HOW_VI))


def _existing(v: View) -> list[str]:
    """Open cards of the kind the advisor met while drafting ("open:JC-…")."""
    out: list[str] = []
    for res in v.rec.tools.get("draft_card") or []:
        if not isinstance(res, dict):
            continue
        for k in ("đã_có_thẻ_cùng_loại", "card_ref"):
            ref = str(res.get(k) or "")
            if ref.startswith("open:") and ref[5:] not in out:
                out.append(ref[5:])
    return out


def vp_cards(v: View) -> Block | None:
    """ONE voucher card with its versions (A / B ...) and, beside it, an open card of the kind:
    the options never replace it and it never replaces the options (#137 7)."""
    opts = _vp_options(v)
    card = next((c for c in v.card_events() if c.get("kind") in VOUCHER_KINDS), None)
    rows: list[list[str]] = []
    refs: list[str | None] = []
    if card is not None or opts:
        label = str((card or {}).get("kind_vi") or "Mã Giảm Giá")
        letters = " / ".join(str(o.get("option")) for o in opts)
        rows.append(
            [
                f"{label} · {len(opts)} phương án" if opts else label,
                f"Nháp · {letters}" if letters else "Nháp",
            ]
        )
        refs.append((card or {}).get("draft_ref"))
    for code in _existing(v):
        rows.append([code, "Đã có trong Đề xuất"])
        refs.append(code)
    if not rows:
        return None
    return v.hand(Block("cards", "", ["Thẻ", "Trạng thái"], rows, refs=refs))


def vp_lead(v: View) -> str | None:
    """The better option and the new orders it needs; plainly "none pays" when every estimable
    option loses profit."""
    opts = _vp_options(v)
    if not opts:
        if not any(d.get("kind") in VOUCHER_KINDS for d in v.rec.drafts):
            return None
        # the engine's reason is internal wording: the seller reads one plain line
        why = "chưa đủ dữ liệu để tính"
        have = _existing(v)
        return f"Juli chưa tính được phương án voucher mới: {why}." + (
            f" Thẻ voucher đang có: {', '.join(have)}." if have else ""
        )
    est = [o for o in opts if o.get("delta_profit") is not None]
    if est and all(float(o["delta_profit"]) <= 0 for o in est):
        top = max(est, key=lambda o: float(o["delta_profit"]))
        head = (
            "Chưa phương án voucher nào có lãi"
            if len(est) == len(opts)
            else "Trong các phương án tính được, chưa phương án nào có lãi"
        )
        return (
            f"{head}: phương án tốt nhất "
            f"({_opt_name(top)}) vẫn {signed(top['delta_profit'])}, nên chưa nên chạy voucher "
            "lúc này."
        )
    span = _week_vi(v)

    def be(o: dict[str, Any]) -> float | None:
        x = _new_group(v, str(o.get("option"))).get("break_even_orders")
        return None if x is None else float(x)

    if est:
        best = max(est, key=lambda o: float(o["delta_profit"]))
    else:
        known = [o for o in opts if be(o) is not None]
        if not known:
            return None
        best = min(known, key=lambda o: float(be(o) or 0.0))
    out = [
        f"{_opt_name(best)[0].upper()}{_opt_name(best)[1:]} là phương án tốt hơn"
        + (f" (Δ lợi nhuận {signed(best['delta_profit'])}/{span})." if est else ".")
    ]
    b0 = be(best)
    if b0 is not None:
        tail = f"Cần thêm khoảng {count(b0)} đơn mới trong {span} để có lãi"
        others = [o for o in opts if o is not best and be(o) is not None]
        if others:
            tail += "; " + "; ".join(
                f"phương án {fmt.short_money(o.get('discount'))}/"
                f"{fmt.short_money(o.get('min_spend'))} cần khoảng {count(be(o))} đơn"
                for o in others
            )
        out.append(tail + ".")
    return " ".join(out)


# ------------------------------------------------------------------ voucher analysis (#137 8)


def _when(start: str, end: str, year: int | None) -> str:
    def one(d: str) -> str:
        if len(d) < 10:
            return d
        y = int(d[:4])
        return f"{d[8:10]}/{d[5:7]}" + ("" if year is None or y == year else f"/{y}")

    if not start:
        return ""
    return one(start) if not end or end == start else f"{one(start)}–{one(end)}"


_SALE_SUFFIX = re.compile(r"\s*\((?:có )?ngày sale[^)]*\)", re.I)
MAX_RUN_ROWS = 4


def va_main(v: View) -> Block | None:
    """The vouchers that ran: same-name vouchers merged, the tail grouped, columns that are all
    "—" left out (#107: no result per voucher), dates with the year when not the window's."""
    f = v.rec.figures("voucher_analysis")
    runs = list(f.get("runs") or [])
    if not runs:
        return None
    end = str((f.get("window") or {}).get("end") or (f.get("total") or {}).get("end") or "")
    year = int(end[:4]) if len(end) >= 4 and end[:4].isdigit() else None
    merged: dict[str, dict[str, Any]] = {}
    for x in runs:
        name = _SALE_SUFFIX.sub("", str(x.get("name") or "")).strip() or "Voucher"
        m = merged.setdefault(name, {"name": name, "starts": [], "ends": [], "uses": [], "res": []})
        m["res"].append(x)
        if x.get("start"):
            m["starts"].append(str(x["start"]))
        if x.get("end") or x.get("start"):
            m["ends"].append(str(x.get("end") or x.get("start")))
        m["uses"].append(x.get("uses"))
    groups = sorted(
        merged.values(),
        key=lambda m: -max((float(u) for u in m["uses"] if u is not None), default=-1),
    )

    def uses_vi(us: list[Any]) -> str:
        return " · ".join(count(u) for u in us) if any(u is not None for u in us) else NODATA

    rows: list[list[str]] = []
    head, tail = (
        (groups, [])
        if len(groups) <= MAX_RUN_ROWS
        else (groups[: MAX_RUN_ROWS - 1], groups[MAX_RUN_ROWS - 1 :])
    )

    def total(m: dict[str, Any], key: str) -> float | None:
        got = [float(x[key]) for x in m["res"] if x.get(key) is not None]
        return sum(got) if got else None

    for m in head:
        one = len(m["res"]) == 1
        rows.append(
            [
                m["name"],
                # several vouchers under one name: no single date range is theirs
                _when(min(m["starts"], default=""), max(m["ends"], default=""), year)
                if one
                else NODATA,
                uses_vi(m["uses"]),
                count(total(m, "orders")),
                show("gmv", total(m, "gmv")),
                show("cost", total(m, "cost")),
                signed(total(m, "profit")),
            ]
        )
        p = total(m, "profit")
        if p is not None and p < 0:
            v.rules.any_loss = True
    if tail:
        us = [float(u) for m in tail for u in m["uses"] if u is not None]
        rng_vi = (
            (f"{count(min(us))}–{count(max(us))}" if min(us) != max(us) else count(us[0]))
            if us
            else NODATA
        )
        rows.append(
            [
                f"Các mã còn lại ({len(tail)})",
                NODATA,
                rng_vi,
                NODATA,
                NODATA,
                NODATA,
                NODATA,
            ]
        )
    cols, rows = drop_empty_columns(
        ["Mã", "Ngày", "Lượt dùng", "Đơn", "GMV", "Chi phí", "Δ lợi nhuận"], rows
    )
    v.rules.metrics |= {"voucher", "orders"}
    return v.hand(Block("by_group", "", cols, rows))


def va_lead(v: View) -> str | None:
    f = v.rec.figures("voucher_analysis")
    t = f.get("total") or {}
    if t.get("orders") is None:
        return None
    out = f"{count(t.get('orders'))} đơn dùng voucher, GMV {show('gmv', t.get('gmv'))}"
    if t.get("cost") is not None:
        out += f", shop chi {show('cost', t.get('cost'))}"
        if t.get("gmv"):
            share = registry_reads.voucher_cost_pct(t["cost"], t["gmv"])  # over those orders' GMV
            if share is not None:
                out += f" ({show('margin', share)} GMV của các đơn này)"
    out += "."
    if t.get("profit") is not None:
        out += f" Δ lợi nhuận so với không chạy: {signed(t['profit'])}."
    uses = [float(x["uses"]) for x in f.get("runs") or [] if x.get("uses") is not None]
    if uses:
        top = max(uses)
        out += f" Mã được dùng nhiều nhất {'chỉ ' if top < 5 else ''}{count(top)} lượt."
    return out


# ------------------------------------------------------------------ week = the shop picture


def _week_rows(v: View) -> list[dict[str, Any]]:
    for res in v.rec.tools.get("week_summary") or []:
        if isinstance(res, dict) and res.get("dòng"):
            return list(res["dòng"])
    return []


def _before_of(cell: str) -> str:
    """ "16–21/11 2,258,280 đ" / "09–15/11 31 (có ngày sale) · 02–08/11 9" -> the last figure."""
    last = cell.split(" · ")[-1]
    m = re.search(r"([-−]?\d[\d.,]*(?:\s?đ)?)\s*(?:\(.*\))?$", last.strip())
    return m.group(1) if m else (cell or NODATA)


def week_main(v: View) -> Block | None:
    """This week vs last week: GMV, orders, ads spend (the shop, not one campaign)."""
    rows: list[list[str]] = []
    for r in _week_rows(v):
        rows.append(
            [
                str(r.get("chỉ_số") or ""),
                str(r.get("tuần_này") or NODATA),
                _before_of(str(r.get("tuần_trước") or "")),
                str(r.get("thay_đổi") or ""),
            ]
        )
    if not rows:
        for e in v.answers():
            if e.get("rows") and "so với" in str(e.get("title_vi") or ""):
                for r in e["rows"]:
                    rows.append(
                        [
                            str(r.get("label_vi") or ""),
                            str(r.get("value_vi") or ""),
                            _before_of(str(r.get("detail_vi") or "")),
                            str((r.get("delta") or {}).get("text_vi") or ""),
                        ]
                    )
                break
    if not rows:
        return None
    _pairs(v, [(r[0], r[2], r[1], r[3], None, None, "") for r in rows])
    v.rules.metrics |= {"gmv", "orders", "spend", "roas"}
    return v.hand(Block("facts", "", ["", "Tuần này", "Tuần trước", "Thay đổi"], rows))


def week_detail(v: View) -> Block | None:
    """Folded: products that changed most, ads by campaign, the other sections step 4 read."""
    lines: list[str] = []
    for res in v.rec.tools.get("product_margins") or []:
        for p in (res.get("sản_phẩm") or [])[:3] if isinstance(res, dict) else []:
            bits = [str(p.get(k)) for k in ("GMV", "tỷ_trọng", "biên") if p.get(k)]
            lines.append(f"{_short(str(p.get('tên') or ''), 40)}: " + " · ".join(bits))
    for c in _ads(v).get("campaigns") or []:
        lines.append(
            f"{short_name(str(c.get('name') or ''))}: ROAS "
            f"{roas_cell(c.get('roas_own'), c.get('roas_shopee'))}, hoà vốn "
            f"{show('roas', c.get('break_even_roas'))}, lãi sau QC {signed(c.get('ads_profit'))}"
        )
    for e in v.answers():
        title = str(e.get("title_vi") or "")
        if not e.get("rows") or "so với" in title or "Việc nên làm" in title:
            continue
        for r in (e.get("rows") or [])[:3]:
            lines.append(
                f"{_short(str(r.get('label_vi') or ''), 40)}: {r.get('value_vi') or ''}"
                + (f" · {r['detail_vi']}" if r.get("detail_vi") else "")
            )
    if not lines:
        return None
    for c in _ads(v).get("campaigns") or []:
        ap = c.get("ads_profit")
        v.rules.entity(
            str(c.get("name") or ""),
            None if ap is None else "neg" if ap < 0 else "pos",
            campaign=True,
        )
    return v.hand(Block("text", "", lines=lines[:9], fold=DETAIL_VI))


def next_cards(v: View) -> Block | None:
    b = next_steps(v)
    if b is None:
        return None
    b.title = ""
    b.rows = [[unnumbered(r[0]), *r[1:]] for r in b.rows]
    return b


def week_lead(v: View) -> str | None:
    """Code's lead when no checked advisor lead exists (run_weekly): GMV's change, the first
    action."""
    rows = _week_rows(v)
    gmv = next((r for r in rows if str(r.get("chỉ_số")) == "GMV"), None)
    out: list[str] = []
    if gmv:
        out.append(f"GMV kỳ này {gmv.get('tuần_này')} ({gmv.get('thay_đổi')} so với kỳ trước).")
    plan = v.plan_rows()
    if plan:
        out.append(f"Việc nên làm trước: {str(plan[0].get('label_vi')).split('. ', 1)[-1]}.")
    return " ".join(out) or None


def _ref(plan_row: dict[str, Any], card: dict[str, Any] | None) -> str | None:
    """The card a plan row points to: its draft, else the open card's code ("Đã có thẻ JC-…")."""
    if card is not None and card.get("draft_ref"):
        return str(card["draft_ref"])
    m = re.search(r"\b(JC-[\w-]+)", str(plan_row.get("value_vi") or ""))
    return m.group(1) if m else None


LIBRARY: dict[str, Builder] = {
    "ads_roas": ads_roas,
    "ads_profit": ads_profit,
    "ads_changes": ads_changes,
    "under_budget": under_budget,
    "voucher_facts": voucher_facts,
    "voucher_cost": voucher_cost,
    "voucher_per_order": voucher_per_order,
    "voucher_groups": voucher_groups,
    "voucher_options": voucher_options,
    "voucher_runs": voucher_runs,
    "headline": headline,
    "drivers": drivers,
    "sale_days": sale_days,
    "next_steps": next_steps,
    "data": data,
    "cards": cards,
    "recommendation": recommendation,
    "assumptions": assumptions,
    # #137
    "ads_main": ads_main,
    "ads_total_main": ads_total_main,
    "ads_detail": ads_detail,
    "ads_cards": ads_cards,
    "assumption_line": assumption_line,
    "vp_options": vp_options,
    "vp_groups": vp_groups,
    "vp_cards": vp_cards,
    "va_main": va_main,
    "week_main": week_main,
    "week_detail": week_detail,
    "next_cards": next_cards,
}
#: #137 (6): the lead of a frame, built by code (verdict + one action + its value)
LEADS: dict[str, Callable[[View], str | None]] = {
    "ads": ads_lead,
    "voucher_plan": vp_lead,
    "voucher_analysis": va_lead,
    "week": week_lead,
}


__all__ = [
    "LIBRARY",
    "NOT_ESTIMABLE_VI",
    "Block",
    "View",
    "render_text",
    "roas_cell",
    "show",
    "signed",
]
