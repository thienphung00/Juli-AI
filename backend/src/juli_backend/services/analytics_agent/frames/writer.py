"""PROTOTYPE frame WRITER (owner #128): step 5 only. It lays out what steps 1-4 of today's Chat
produced (the recorded events, the advisor's tool results, the card drafts) in the frame's fixed
blocks. It makes no query, no engine call and picks no window: a figure step 4 did not produce is
listed under "needs step-4 data", never computed. A refusal / unsupported / question from steps
1-3 is rendered as it is.

Input (`Recorded`): `events` = the final turn's events that steps 1-4 emitted (today's writer
text removed), `tools` = advisor tool name -> its results, `cards` = `AnswerResult.cards`,
`drafts` = the advisor's draft attempts (routing).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from juli_backend.services.analytics_agent.frames import blocks as B
from juli_backend.services.analytics_agent.frames import numfmt as F
from juli_backend.services.analytics_agent.frames.validator import SlotRules

VOUCHER_LEVERS = {"min_spend_voucher", "voucher", "voucher_cap", "follower_voucher"}

#: what each frame block needs that step 4 does not hand over today (the full build's inputs)
NEEDS = {
    "ads.shopee_roas": "ROAS Shopee (GMV gồm sản phẩm khác) từng chiến dịch",
    "ads.own_orders": "đơn của sản phẩm chiến dịch (direct_order của Shopee) từng chiến dịch",
    "ads.profit_per_order": "lợi nhuận mỗi đơn và CPA từng chiến dịch (#121)",
    "ads.ads_profit": "lợi nhuận QC = đơn × (lợi nhuận/đơn − CPA) từng chiến dịch",
    "ads.card_delta": "Δ lợi nhuận / ngày của thẻ quảng cáo (engine: F6)",
    "ads.campaigns": "bảng chiến dịch (công cụ campaigns chưa được gọi ở bước 4)",
    "v.share_at_min": "tỷ lệ đơn ≥ từng mức tối thiểu (phân bố giá trị đơn)",
    "v.margin": "lợi nhuận sau phí % (trước quảng cáo)",
    "v.fee_rate": "tỷ lệ phí sàn để tính chi phí thật của mức giảm",
    "v.per_order": "lợi nhuận một đơn đúng mức tối thiểu, có / không voucher",
    "v.groups": "số đơn theo nhóm (đã trên mức / tăng giỏ / mới) và hoà vốn",
    "v.options": "phiên bản A/B của thẻ voucher với Δ lợi nhuận (thẻ nháp chưa tạo được)",
    "v.facts": "số đơn, AOV của kỳ nền (công cụ week_summary chưa được gọi)",
}


@dataclass
class Written:
    frame: str  # voucher | ads | passthrough
    blocks: list[B.Block]
    rules: SlotRules
    needs: list[str]
    slot_facts: list[str] = field(default_factory=list)
    slot_purpose: str = ""
    fallback: str = ""


# ------------------------------------------------------------------ helpers


def vn_to_frame(s: str) -> str:
    """Re-format a step-4 string ("8.728.160đ", "42,8%", "ROAS 3,99") in the prototype's
    format ("8,728,160 đ", "42.8 %", "3.99"). Layout only: the value is the same."""

    def num(m: re.Match[str]) -> str:
        t = m.group(0)
        if "," in t:
            whole, dec = t.rsplit(",", 1)
            return f"{int(whole.replace('.', '')):,}.{dec}"
        if re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
            return f"{int(t.replace('.', '')):,}"
        return t

    out = re.sub(r"(?<![\d/])\d[\d.,]*\d(?![\d/])|(?<![\d/.,])\d(?![\d/.,])", num, s)
    out = re.sub(r"(\d)đ", r"\1 đ", out)
    return re.sub(r"(\d)%", r"\1 %", out)


def _num(s: str | None) -> float | None:
    if not s:
        return None
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", vn_to_frame(s))
    return None if m is None else float(m.group(0).replace(",", ""))


def _campaign_cells(row: dict[str, Any]) -> dict[str, Any]:
    """A step-4 campaign row ("Lãi · ROAS 3,99 · hoà vốn 3,21", "chi 556.041đ · GMV ...")."""
    value = str(row.get("value_vi") or "")
    detail = str(row.get("detail_vi") or "")
    verdict = value.split("·")[0].strip()
    roas = re.search(r"ROAS ([\d.,]+|chưa tính)", value)
    be = re.search(r"hoà vốn (.+)$", value)
    spend = re.search(r"chi ([\d.]+đ)", detail)
    gmv = re.search(r"GMV ([\d.]+đ)", detail)
    return {
        "name": str(row.get("label_vi") or ""),
        "verdict": verdict,
        "roas": vn_to_frame(roas.group(1)) if roas else F.NODATA,
        "be": vn_to_frame(be.group(1).strip()) if be else F.NODATA,
        "spend": vn_to_frame(spend.group(1)) if spend else F.NODATA,
        "gmv": vn_to_frame(gmv.group(1)) if gmv else F.NODATA,
    }


def _plan_rows(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for e in events:
        if e.get("type") == "data_answer" and str(e.get("title_vi", "")).startswith("Việc nên làm"):
            return list(e.get("rows") or [])
    return []


def _campaign_rows(rec: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    for res in rec.get("tools", {}).get("campaigns") or []:
        rows = res.get("chiến_dịch") if isinstance(res, dict) else None
        if rows:
            return rows, res.get("kỳ")
    for e in rec["events"]:
        if e.get("type") == "data_answer" and "chiến dịch" in str(e.get("title_vi", "")).casefold():
            rows = [r for r in e.get("rows") or [] if "ROAS" in str(r.get("value_vi", ""))]
            if rows:
                return rows, e.get("window_vi")
    return [], None


def _window(rec: dict[str, Any]) -> tuple[str, str]:
    for e in rec["events"]:
        if e.get("window_vi"):
            return str(e["window_vi"]), str(e.get("fresh_vi") or "")
    for res_list in rec.get("tools", {}).values():
        for res in res_list:
            if isinstance(res, dict) and res.get("kỳ"):
                return str(res["kỳ"]), str(res.get("số_liệu_đến") or "")
    return F.NODATA, ""


def _card_delta(card: dict[str, Any]) -> tuple[str, str | None]:
    """Δ lợi nhuận / ngày of a draft's engine card, else "Chưa ước tính được" + its reason."""
    eng = card.get("engine_card") or {}
    body = eng.get("card") if isinstance(eng.get("card"), dict) else eng
    fc = (body or {}).get("forecast") or {}
    if not fc.get("estimable"):
        return "Chưa ước tính được", fc.get("reason_text") or "chưa đủ số liệu"
    p = (fc.get("metrics") or {}).get("profit") or {}
    days = p.get("days") or fc.get("days") or 1
    d = p.get("delta")
    return (F.signed_money(None if d is None else d / days), None)


def passthrough(rec: dict[str, Any]) -> Written | None:
    """Steps 1-3 stopped (unsupported, a question, a refusal): render it as it is."""
    evs = rec["events"]
    blocks: list[B.Block] = []
    for e in evs:
        t = e.get("type")
        if t == "unsupported":
            blocks.append(B.explain("Juli trả lời", [str(e.get("text_vi"))]))
        elif t == "needs_choice":
            opts = " · ".join(
                str(o.get("label_vi") or o.get("value")) for o in e.get("options") or []
            )
            blocks.append(B.explain("Juli hỏi lại", [str(e.get("question_vi")), opts]))
        elif t == "text_delta" and e.get("origin") == "steps1_4":  # a refusal steps 1-4 wrote
            blocks.append(B.explain("Juli trả lời", [str(e.get("text"))]))
    if blocks and not any(e.get("type") in ("data_answer", "card") for e in evs):
        return Written("passthrough", blocks, SlotRules(), [])
    return None


def pick_frame(rec: dict[str, Any]) -> str:
    levers = [str(r.get("lever") or "") for r in _plan_rows(rec["events"])]
    levers += [str(c.get("kind") or "") for c in rec.get("cards") or []]
    levers += [str(d.get("kind") or "") for d in rec.get("drafts") or []]
    first = next((lv for lv in levers if lv), "")
    if first in VOUCHER_LEVERS:
        return "voucher"
    if first.startswith("ads_") or _campaign_rows(rec)[0]:
        return "ads"
    if any(lv in VOUCHER_LEVERS for lv in levers):
        return "voucher"
    return "generic"


# ------------------------------------------------------------------ frames


def write_ads(rec: dict[str, Any]) -> Written:
    win, fresh = _window(rec)
    rows, kw = _campaign_rows(rec)
    rules = SlotRules(
        metrics={"roas", "profit", "spend", "gmv"}, windows={"30 ngày qua", "7 ngày qua"}
    )
    rules.hand(win)
    needs: list[str] = []
    blocks: list[B.Block] = []
    cells = [_campaign_cells(r) for r in rows]
    if cells:
        t1 = [[c["name"], c["roas"], c["be"], c["verdict"]] for c in cells]
        blocks.append(
            B.campaign_table(
                f"1. ROAS so với hoà vốn ({kw or win})",
                ["Chiến dịch", "ROAS", "ROAS hoà vốn", ""],
                t1,
                note=fresh or None,
            )
        )
        needs += [NEEDS["ads.shopee_roas"]]
        for c in cells:
            rules.entity(c["name"], "neg" if c["verdict"] == "Lỗ" else "pos")
        t2 = [[c["name"], c["spend"], c["gmv"], F.NODATA, F.NODATA] for c in cells]
        blocks.append(
            B.campaign_table(
                "2. Lợi nhuận quảng cáo từng chiến dịch",
                ["Chiến dịch", "Chi phí QC", "GMV", "Đơn SP chiến dịch", "Lợi nhuận QC"],
                t2,
                note="Cần dữ liệu bước 4: đơn, lợi nhuận/đơn, CPA, lợi nhuận QC.",
            )
        )
        needs += [NEEDS["ads.own_orders"], NEEDS["ads.profit_per_order"], NEEDS["ads.ads_profit"]]
    else:
        needs.append(NEEDS["ads.campaigns"])
    # 3 changes: step 4's plan rows + its drafts
    plan = _plan_rows(rec["events"])
    lines = []
    drafts = {str(c.get("kind")): c for c in rec.get("cards") or []}
    for r in plan[:3]:
        line = {
            "title": f"{r.get('label_vi')} — {r.get('value_vi')}",
            "delta": "Cần dữ liệu bước 4",
            "status": "Đã có" if "Đã có thẻ" in str(r.get("value_vi")) else "Nháp",
        }
        draft = (
            drafts.pop(str(r.get("lever")), None) if "Thẻ nháp" in str(r.get("value_vi")) else None
        )
        if draft is not None:  # the draft step 4 built for this row: its engine Δ
            d, why = _card_delta(draft)
            line["delta"] = d
            line["note"] = None if why is None else f"{r.get('label_vi')}: {why}"
        lines.append(line)
    for c in drafts.values():
        d, why = _card_delta(c)
        lines.append(
            {
                "title": str(c.get("kind_vi") or c.get("kind")),
                "delta": d,
                "note": None if why is None else f"{c.get('kind')}: {why}",
            }
        )
    if lines:
        blocks.append(B.card_list("3. Thay đổi đề xuất", lines[:3]))
        if any(ln["delta"] == "Cần dữ liệu bước 4" for ln in lines[:3]):
            needs.append(NEEDS["ads.card_delta"])
    idle = rec.get("tools", {}).get("idle_budget_days") or []
    days = [d for res in idle if isinstance(res, dict) for d in res.get("ngày") or []]
    if days:
        blocks.append(
            B.explain(
                "Ngày chi dưới ngân sách",
                [
                    vn_to_frame(f"{d['ngày']}: chi {d['chi']} / ngân sách {d['ngân_sách']}")
                    for d in days
                ],
            )
        )
    # 4 recommendation = step 4's first plan row (its order)
    rec_lines = []
    if plan:
        rec_lines.append(f"Juli gợi ý: {str(plan[0].get('label_vi')).split('. ', 1)[-1]}.")
        if plan[0].get("detail_vi"):
            rec_lines.append(vn_to_frame(str(plan[0]["detail_vi"])))
    elif cells:
        losers = [c for c in cells if c["verdict"] == "Lỗ"]
        rec_lines.append(
            f"Chiến dịch dưới hoà vốn: {', '.join(c['name'] for c in losers)}."
            if losers
            else "Không chiến dịch nào dưới hoà vốn."
        )
    blocks.append(B.explain("4. Juli gợi ý", rec_lines or [F.NODATA]))
    blocks.append(
        B.assumptions(
            [f"Kỳ: {kw or win}. {fresh}".strip(), "ROAS hoà vốn như bước 4 tính (cả shop khi ghi)."]
        )
    )
    for bl in blocks:
        bl.hand_to(rules)
    facts = [" | ".join(r) for bl in blocks for r in bl.rows] + rec_lines
    return Written(
        "ads",
        blocks,
        rules,
        needs,
        facts,
        "vấn đề chính của quảng cáo (một câu)",
        "Xem bảng ROAS so với hoà vốn ở trên.",
    )


def write_voucher(rec: dict[str, Any]) -> Written:
    win, fresh = _window(rec)
    rules = SlotRules(
        metrics={"orders", "aov", "profit", "margin", "voucher", "gmv"}, windows=set()
    )
    rules.hand(win)
    needs: list[str] = []
    blocks: list[B.Block] = []
    ws = rec.get("tools", {}).get("week_summary") or []
    rows = [r for res in ws if isinstance(res, dict) for r in res.get("dòng") or []]
    if rows:
        k = ws[0].get("kỳ") if isinstance(ws[0], dict) else win
        blocks.append(
            B.Block(
                "facts",
                f"1. Số liệu shop ({k})",
                ["Chỉ số", "Kỳ này", "Kỳ trước"],
                [
                    [
                        str(r["chỉ_số"]),
                        vn_to_frame(str(r["tuần_này"])),
                        vn_to_frame(str(r["tuần_trước"])),
                    ]
                    for r in rows
                ],
            )
        )
        rules.metrics |= {"roas", "spend"}  # the facts table shows them (week_summary rows)
        rules.windows.add("tuần này")
        rules.windows.add("tuần trước")
    else:
        needs.append(NEEDS["v.facts"])
    needs += [NEEDS["v.share_at_min"], NEEDS["v.margin"]]
    blocks.append(B.explain("2. Chi phí voucher tính thế nào", ["Cần dữ liệu bước 4."]))
    needs.append(NEEDS["v.fee_rate"])
    blocks.append(B.explain("3. Lợi nhuận một đơn đúng mức tối thiểu", ["Cần dữ liệu bước 4."]))
    needs.append(NEEDS["v.per_order"])
    blocks.append(B.explain("4. Tổng lợi nhuận theo nhóm đơn", ["Cần dữ liệu bước 4."]))
    needs.append(NEEDS["v.groups"])
    # 5 options: a voucher draft's versions, else step 4's plan + its draft attempts
    opts_rows: list[list[str]] = []
    deltas: list[float] = []
    for c in rec.get("cards") or []:
        if c.get("kind") not in VOUCHER_LEVERS:
            continue
        eng = c.get("engine_card") or {}
        body = eng.get("card") if isinstance(eng.get("card"), dict) else eng
        for v in (body or {}).get("versions") or []:
            r = v.get("result") or {}
            fp = ((r.get("forecast") or {}).get("metrics") or {}).get("profit") or {}
            d, days = fp.get("delta"), fp.get("days")
            label = vn_to_frame(str(v.get("label")))
            if r.get("estimable") and d is not None:
                deltas.append(float(d))
                lo, hi, now = fp.get("low"), fp.get("high"), fp.get("hien_tai")
                rng = (
                    f"{F.signed_money(lo - now)} … {F.signed_money(hi - now)}"
                    if None not in (lo, hi, now)
                    else ""
                )
                opts_rows.append([label, f"Δ lợi nhuận {F.signed_money(d)} / {days} ngày", rng])
            else:
                why = (r.get("forecast") or {}).get("reason_text") or r.get("message") or ""
                opts_rows.append([label, "Chưa ước tính được", str(why)])
    plan = _plan_rows(rec["events"])
    for r in plan:
        if r.get("lever") in VOUCHER_LEVERS:
            opts_rows.append(
                [
                    str(r.get("label_vi")),
                    str(r.get("value_vi")),
                    vn_to_frame(str(r.get("detail_vi") or "")),
                ]
            )
    for d in rec.get("drafts") or []:
        if d.get("kind") in VOUCHER_LEVERS and d.get("status") == "none":
            opts_rows.append([str(d["kind"]), "Juli chưa tạo được thẻ nháp", str(d.get("reason"))])
    if not deltas:
        needs.append(NEEDS["v.options"])
    rec_line = (
        f"Juli gợi ý: {str(plan[0].get('label_vi')).split('. ', 1)[-1]}." if plan else F.NODATA
    )
    blocks.append(B.Block("options", "5. Phương án", ["", "", ""], opts_rows, lines=[rec_line]))
    if deltas:
        rules.profit_direction = "pos" if max(deltas) > 0 else "neg"
    blocks.append(B.assumptions([f"Kỳ: {win}. {fresh}".strip()]))
    for bl in blocks:
        bl.hand_to(rules)
    facts = [" | ".join(r) for bl in blocks for r in bl.rows] + [rec_line]
    return Written(
        "voucher",
        blocks,
        rules,
        needs,
        facts,
        "vì sao Juli gợi ý như vậy (một câu)",
        "Xem phương án ở trên.",
    )


def write_generic(rec: dict[str, Any]) -> Written:
    blocks = []
    rules = SlotRules(metrics=set(), windows=set())
    lead = [e for e in rec["events"] if e.get("origin") == "step4_lead"]
    if not any(e.get("type") == "data_answer" for e in rec["events"]) and lead:
        # step 4 handed only its plan's lead line: no frame block can be filled from it
        blocks.append(B.explain("Bước 4 (advisor) viết", [vn_to_frame(str(lead[0].get("text")))]))
    for e in rec["events"]:
        if e.get("type") == "data_answer":
            rows = [
                [vn_to_frame(str(r.get(k) or "")) for k in ("label_vi", "value_vi", "detail_vi")]
                for r in e.get("rows") or []
            ]
            blocks.append(B.Block("facts", str(e.get("title_vi")), ["", "", ""], rows))
    for bl in blocks:
        bl.hand_to(rules)
    return Written("generic", blocks, rules, [], [], "", "")


def write(rec: dict[str, Any]) -> Written:
    pt = passthrough(rec)
    if pt is not None:
        return pt
    frame = pick_frame(rec)
    if frame == "ads":
        return write_ads(rec)
    if frame == "voucher":
        return write_voucher(rec)
    return write_generic(rec)


__all__ = ["NEEDS", "Written", "pick_frame", "vn_to_frame", "write"]
