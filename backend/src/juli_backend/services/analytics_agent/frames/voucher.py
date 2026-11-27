"""PROTOTYPE voucher-plan frame (owner #124 Q2): 1 shop facts, 2 how the cost works, 3 profit per
order with / without at the minimum, 4 total profit by group with break-even, 5 options A/B (one
card, versions) + recommendation, 6 assumptions. Code builds every figure; the small model writes
only the "why" sentence (`slot`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from juli_backend.services.analytics_agent.frames import blocks as B
from juli_backend.services.analytics_agent.frames import numfmt as F
from juli_backend.services.analytics_agent.frames.validator import SlotRules

#: share of the orders just under a minimum that move up to it (assumption, stated in step 6)
TAKE_UP_MOVE = 0.30
#: "just under" = from this share of the minimum up to it
BAND_LOW = 0.80
FALLBACK_LOSS = (
    "Phần lợi nhuận mất ở các đơn đã trên mức tối thiểu lớn hơn phần thêm từ đơn tăng giỏ."
)


@dataclass
class Option:
    label: str
    min_spend: int
    discount: int


@dataclass
class Frame:
    blocks: list[B.Block]
    rules: SlotRules
    slot_facts: list[str]
    slot_purpose: str
    fallback: str
    figures: dict[str, Any] = field(default_factory=dict)  # raw values for the checks


def options_for(order_values: list[float]) -> list[Option]:
    """A near the median order, B near the 75th percentile; discount ≈ 5 % / 6 % of the minimum."""

    def q(p: float) -> float:
        v = sorted(order_values)
        return v[min(len(v) - 1, int(p * (len(v) - 1)))] if v else 100_000.0

    a = int(math.ceil(q(0.5) / 10_000) * 10_000)
    b = int(math.ceil(q(0.75) / 10_000) * 10_000)
    if b <= a:
        b = a + 50_000
    return [
        Option("A", a, int(round(a * 0.05 / 1000) * 1000)),
        Option("B", b, int(round(b * 0.06 / 1000) * 1000)),
    ]


def _engine_row(ver: dict[str, Any] | None) -> dict[str, Any]:
    if not ver or not ver.get("ok"):
        why = (ver or {}).get("refusal") or {}
        text = why.get("text") if isinstance(why, dict) else str(why or "")
        return {"estimable": False, "reason": text or "Juli chưa tạo được phương án này."}
    r = ver.get("result") or {}
    if not r.get("estimable"):
        return {
            "estimable": False,
            "reason": r.get("reason_text") or (r.get("forecast") or {}).get("reason_text") or "",
        }
    d = (r.get("delta") or {}).get("profit") or {}
    return {
        "estimable": True,
        "delta": d.get("value"),
        "low": d.get("low"),
        "high": d.get("high"),
        "days": r.get("days"),
        "basis": r.get("basis"),
        "weak": bool(r.get("basis_weak")),
        "cost": (r.get("cost") or {}).get("total"),
    }


def build(
    inp: dict[str, Any],
    opts: list[Option],
    plan: tuple[date, date],
    *,
    base_phrase: str,
    plan_phrase: str,
) -> Frame:
    a, b = inp["window"]
    wdays = (b - a).days + 1
    pdays = (plan[1] - plan[0]).days + 1
    scale = pdays / wdays
    vals: list[float] = inp["order_values"]
    n_line = len(vals)
    m = inp["margin_rate"]
    f = inp["fee_rate"] or 0.0
    rules = SlotRules(
        metrics={"orders", "aov", "profit", "margin", "voucher", "fee"},
        windows={base_phrase, plan_phrase},
    )
    blocks: list[B.Block] = []
    fig: dict[str, Any] = {"orders": inp["orders"], "aov": inp["aov"], "margin_pct": None}

    # 1 shop facts
    rows = [
        (f"Đơn ({base_phrase}, {F.window(a, b)})", F.count(inp["orders"])),
        ("AOV", F.money(inp["aov"])),
    ]
    for o in opts:
        share = sum(1 for v in vals if v >= o.min_spend) / n_line * 100 if n_line else None
        rows.append((f"Đơn từ {F.money(o.min_spend)} trở lên", F.pct(share, 0)))
    rows.append(("Lợi nhuận sau phí (trước quảng cáo)", F.pct(None if m is None else m * 100)))
    vf = inp.get("voucher") or {}
    if vf.get("orders") is not None:
        rows.append((f"Đơn đã dùng voucher shop ({base_phrase})", F.count(vf["orders"])))
        rows.append(("Chi phí voucher shop đã chịu", F.money(vf.get("cost"))))
    fig["margin_pct"] = None if m is None else m * 100
    blocks.append(
        B.facts_table(
            "1. Số liệu shop",
            rows,
            note="Lợi nhuận sau phí tính trên các đơn đã biết đủ chi phí "
            f"({inp.get('known_share_label') or '—'}).",
        )
    )

    # 2 how the cost works
    lines = [f"Phí sàn tính trên số tiền khách trả: {F.pct(f * 100)}."]
    for o in opts:
        c = o.discount * (1 - f)
        lines.append(
            f"Phương án {o.label}: giảm {F.money(o.discount)} → lợi nhuận mỗi đơn dùng mã giảm "
            f"{F.money(o.discount)} × (1 − {F.pct(f * 100)}) = {F.money(c)}."
        )
    blocks.append(B.explain("2. Chi phí voucher tính thế nào", lines))

    # 3 profit per order with / without at the minimum
    po_rows = []
    for o in opts:
        without = o.min_spend * m if m is not None else None
        with_ = without - o.discount * (1 - f) if without is not None else None
        po_rows.append([f"{o.label}: đơn {F.money(o.min_spend)}", F.money(without), F.money(with_)])
    blocks.append(
        B.per_order_with_without(
            "3. Lợi nhuận một đơn đúng mức tối thiểu",
            ["Đơn", "Không voucher", "Có voucher"],
            po_rows,
        )
    )

    # 4 total profit by group, plan days
    g_rows = []
    totals: dict[str, dict[str, float | None]] = {}
    for o in opts:
        c = o.discount * (1 - f)
        n1 = sum(1 for v in vals if v >= o.min_spend) * scale
        band = [v for v in vals if BAND_LOW * o.min_spend <= v < o.min_spend]
        n2 = len(band) * TAKE_UP_MOVE * scale
        gain2 = (o.min_spend - (sum(band) / len(band))) * m - c if band and m is not None else None
        d1 = -n1 * c
        d2 = n2 * gain2 if gain2 is not None else 0.0
        per_new = o.min_spend * m - c if m is not None else None
        total = d1 + d2
        need = -total / per_new if (per_new and per_new > 0 and total < 0) else 0.0
        totals[o.label] = {"total": total, "need": need}
        g_rows += [
            [o.label, "Đã trên mức tối thiểu", F.count(n1, 1), F.signed_money(d1)],
            [o.label, "Tăng giỏ lên mức tối thiểu", F.count(n2, 1), F.signed_money(d2)],
            [
                o.label,
                "Đơn mới",
                F.count(need, 1) + " (để hoà vốn)",
                F.signed_money(per_new) + " / đơn" if per_new is not None else F.NODATA,
            ],
            [o.label, "Cộng (chưa tính đơn mới)", "", F.signed_money(total)],
        ]
    blocks.append(
        B.by_group_total(
            f"4. Tổng lợi nhuận theo nhóm đơn ({plan_phrase}, {F.window(*plan)})",
            ["PA", "Nhóm", "Đơn", "Δ lợi nhuận"],
            g_rows,
            note="Hoà vốn = số đơn mới cần có để bù phần giảm ở hai nhóm đầu.",
        )
    )

    # 5 options A/B: one card, versions; Δ profit from the engine
    vers = (inp.get("engine") or {}).get("versions") or []
    eng = [_engine_row(vers[i] if i < len(vers) else None) for i in range(len(opts))]
    if (inp.get("engine") or {}).get("error"):
        eng = [
            {"estimable": False, "reason": "Juli chưa tạo được phương án cho các ngày này."}
        ] * len(opts)
    o_rows = []
    for o, e in zip(opts, eng):
        if e["estimable"]:
            o_rows.append(
                [
                    f"Phiên bản {o.label}",
                    f"Giảm {F.money(o.discount)}, đơn từ {F.money(o.min_spend)}",
                    F.signed_money(e["delta"]),
                    f"{F.signed_money(e['low'])} … {F.signed_money(e['high'])}",
                ]
            )
        else:
            o_rows.append(
                [
                    f"Phiên bản {o.label}",
                    f"Giảm {F.money(o.discount)}, đơn từ {F.money(o.min_spend)}",
                    "Chưa ước tính được",
                    e["reason"],
                ]
            )
    est = [(o, e) for o, e in zip(opts, eng) if e["estimable"] and e["delta"] is not None]
    if est:
        best_o, best_e = max(est, key=lambda t: t[1]["delta"])
        if best_e["delta"] > 0:
            rec = (
                f"Juli gợi ý: phiên bản {best_o.label} "
                f"(Δ lợi nhuận {F.signed_money(best_e['delta'])} cho {pdays} ngày)."
            )
            fallback = (
                f"Phiên bản {best_o.label} giữ được lợi nhuận vì mức giảm nhỏ "
                "so với lợi nhuận mỗi đơn đúng mức tối thiểu."
            )
        else:
            rec = (
                f"Juli gợi ý: chưa nên chạy voucher; nếu vẫn chạy, chọn phiên bản {best_o.label} "
                f"(Δ lợi nhuận {F.signed_money(best_e['delta'])} cho {pdays} ngày, giảm ít nhất)."
            )
            fallback = FALLBACK_LOSS
    else:
        best = max(opts, key=lambda o: totals[o.label]["total"] or -1e18)
        rec = (
            f"Juli chưa ước tính được hai phiên bản cho {F.window(*plan)}; theo bước 4, phiên bản "
            f"{best.label} giảm lợi nhuận ít hơn ({F.signed_money(totals[best.label]['total'])})."
        )
        fallback = (
            "Phần lợi nhuận mất ở các đơn đã trên mức tối thiểu lớn hơn phần thêm từ đơn tăng giỏ."
        )
    card = {
        "title": "Voucher toàn shop · đơn tối thiểu",
        "status": "Nháp",
        "versions": [
            {"label": o.label, "min_spend": o.min_spend, "discount": o.discount, **e}
            for o, e in zip(opts, eng)
        ],
        "dates": [plan[0].isoformat(), plan[1].isoformat()],
    }
    blocks.append(
        B.options(
            f"5. Phương án (1 thẻ, 2 phiên bản, {F.window(*plan)})",
            ["", "Thiết lập", f"Δ lợi nhuận ({pdays} ngày)", "Khoảng / lý do"],
            o_rows,
            rec,
            card,
        )
    )

    # 6 assumptions
    weak = any(e.get("weak") or e.get("basis") == "prior" for e in eng if e["estimable"])
    blocks.append(
        B.assumptions(
            [
                f"Nền: {base_phrase} ({F.window(a, b)}), quy về {pdays} ngày của kế hoạch.",
                "Mọi đơn đã trên mức tối thiểu đều dùng mã.",
                f"{F.pct(TAKE_UP_MOVE * 100, 0)} đơn từ {F.pct(BAND_LOW * 100, 0)} "
                "đến dưới mức tối thiểu tăng giỏ lên đúng mức đó.",
                f"Lợi nhuận sau phí: {inp.get('known_share_label') or '—'}.",
                "Bước 5 (Juli dự kiến): "
                + (
                    "theo mức chung, shop chưa có đủ lịch sử voucher (bằng chứng yếu)."
                    if weak
                    else "theo số liệu của shop."
                    if est
                    else "chưa có."
                ),
            ]
        )
    )
    for bl in blocks:
        bl.hand_to(rules)
    facts = [f"{r[0]}: {r[1]}" for bl in blocks if bl.kind == "facts" for r in bl.rows]
    facts += [" | ".join(r) for bl in blocks if bl.kind in ("options",) for r in bl.rows]
    facts += [bl.lines[0] for bl in blocks if bl.kind == "options"]
    facts += [
        " | ".join(r) for bl in blocks if bl.kind == "by_group" for r in bl.rows if "Cộng" in r[1]
    ]
    fig.update({"options": [o.__dict__ for o in opts], "engine": eng, "totals": totals})
    return Frame(blocks, rules, facts, "vì sao Juli gợi ý như vậy (một câu)", fallback, fig)


__all__ = ["BAND_LOW", "TAKE_UP_MOVE", "Frame", "Option", "build", "options_for"]
