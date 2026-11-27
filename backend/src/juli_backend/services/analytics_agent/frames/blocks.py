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

from juli_backend.services.analytics_agent import fmt
from juli_backend.services.analytics_agent.frames.contract import Step4
from juli_backend.services.analytics_agent.frames.validator import SlotRules

NODATA = fmt.NODATA
NOT_ESTIMABLE_VI = "Chưa ước tính được"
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
        return d

    def strings(self) -> list[str]:
        return [self.title, *self.columns, *(c for r in self.rows for c in r), *self.lines] + (
            [self.note] if self.note else []
        )


def render_text(blocks: list[Block]) -> str:
    """Plain text of a framed answer (the bank / a log)."""
    out: list[str] = []
    for b in blocks:
        out.append(f"## {b.title}")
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
            note="ROAS = GMV sản phẩm của chiến dịch ÷ chi phí; trong ngoặc là ROAS Shopee."
            if any("Shopee:" in x[1] for x in rows)
            else None,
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
                note="Lợi nhuận QC = đơn SP chiến dịch × (lợi nhuận mỗi đơn − CPA).",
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
            note="Hoà vốn = số đơn mới cần có để bù phần giảm ở hai nhóm đầu.",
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
                if camp and r.get("label_vi"):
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
