"""PROTOTYPE ads-optimisation frame (owner #124 Q2, #121): 1 per campaign own-product ROAS vs
break-even (Shopee's in brackets when different), 2 ads profit per campaign = own orders ×
(profit/order − CPA), 3 changes with Δ profit/day (engine, else "Chưa ước tính được" + reason),
4 recommendation, 5 assumptions. The small model writes only the "main problem" sentence.
"""

from __future__ import annotations

from typing import Any

from juli_backend.services.analytics_agent.frames import blocks as B
from juli_backend.services.analytics_agent.frames import numfmt as F
from juli_backend.services.analytics_agent.frames.validator import SlotRules
from juli_backend.services.analytics_agent.frames.voucher import Frame

MAX_CARDS = 3  # owner #124 Q5


def _roas(own: float | None, shopee: float | None) -> str:
    if own is None:
        return F.NODATA
    s = F.ratio(own)
    return s if shopee is None or F.ratio(shopee) == s else f"{s} (Shopee: {F.ratio(shopee)})"


def _short(name: str, n: int = 38) -> str:
    return name if len(name) <= n else name[: n - 1] + "…"


def _card_line(c: dict[str, Any]) -> dict[str, str]:
    card = c.get("card") or {}
    title = card.get("title") or c["kind"]
    if c.get("refused"):
        return {
            "title": title,
            "delta": "Chưa ước tính được",
            "note": f"{_short(title)}: Juli chưa tạo được thẻ ({c['refused']}).",
        }
    fc = card.get("forecast") or {}
    if not fc.get("estimable"):
        return {
            "title": title,
            "delta": "Chưa ước tính được",
            "note": f"{_short(title)}: {fc.get('reason_text') or 'chưa đủ số liệu'}",
        }
    p = (fc.get("metrics") or {}).get("profit") or {}
    days = p.get("days") or fc.get("days") or 1
    d = p.get("delta")
    return {"title": title, "delta": F.signed_money(None if d is None else d / days)}


def build(inp: dict[str, Any], *, base_phrase: str) -> Frame:
    a, b = inp["window"]
    camps = inp["campaigns"]
    rules = SlotRules(
        metrics={"roas", "profit", "spend", "orders", "cpa", "gmv", "aov"},
        windows={base_phrase},
    )
    blocks: list[B.Block] = []

    # 1 ROAS own products vs break-even
    r1 = []
    for c in camps:
        be = c["break_even"]
        own = c["roas_own"]
        verdict = (
            F.NODATA
            if own is None or be is None
            else "Trên hoà vốn"
            if own >= be
            else "Dưới hoà vốn"
        )
        r1.append(
            [
                _short(c["name"]) + ("" if c["running"] else " (đã dừng)"),
                _roas(own, c["roas_shopee"]),
                F.ratio(be) + (" (cả shop)" if c.get("break_even_scope") else ""),
                verdict,
            ]
        )
    blocks.append(
        B.campaign_table(
            f"1. ROAS sản phẩm của chiến dịch so với hoà vốn ({base_phrase}, {F.window(a, b)})",
            ["Chiến dịch", "ROAS", "ROAS hoà vốn", ""],
            r1,
            note=(
                "ROAS = GMV các sản phẩm chiến dịch quảng cáo ÷ chi phí; "
                "trong ngoặc là ROAS Shopee (gồm đơn sản phẩm khác)."
            ),
        )
    )

    # 2 ads profit per campaign
    r2 = []
    for c in camps:
        r2.append(
            [
                _short(c["name"]),
                F.money(c["spend"]),
                F.count(c["own_orders"], 1),
                F.money(c["profit_per_order"]),
                F.money(c["cpa"]),
                F.signed_money(c["ads_profit"]),
            ]
        )
    blocks.append(
        B.campaign_table(
            "2. Lợi nhuận quảng cáo từng chiến dịch",
            [
                "Chiến dịch",
                "Chi phí QC",
                "Đơn SP chiến dịch",
                "Lợi nhuận / đơn",
                "CPA",
                "Lợi nhuận QC",
            ],
            r2,
            note="Lợi nhuận QC = đơn SP chiến dịch × (lợi nhuận mỗi đơn − CPA).",
        )
    )

    # 3 changes (engine cards, max 3) + text-only actions (#124 Q6)
    lines = [_card_line(c) for c in inp["cards"][:MAX_CARDS]]
    cb = B.card_list("3. Thay đổi đề xuất (thẻ Nháp)", lines)
    have = {(c.get("campaign_key"), c["kind"]) for c in inp["cards"][:MAX_CARDS]}
    for c in camps:
        losing = c["ads_profit"] is not None and c["ads_profit"] < 0
        if (
            losing
            and c["running"]
            and not any(k in have for k in ((key, "ads_pause") for key in c["keys"]))
        ):
            cb.lines.append(
                f"{_short(c['name'])}: lỗ {F.signed_money(c['ads_profit'])} — "
                "nên tắt hoặc hạ giá thầu (chưa có thẻ cho việc này)."
            )
    if not lines:
        cb.lines.append("Juli chưa có thẻ quảng cáo nào cho shop lúc này.")
    blocks.append(cb)

    # 4 recommendation (code picks)
    running = [c for c in camps if c["running"]]
    losers = [c for c in running if c["ads_profit"] is not None and c["ads_profit"] < 0]
    strong = [
        c
        for c in running
        if c["roas_own"] is not None and c["break_even"] and c["roas_own"] >= 1.2 * c["break_even"]
    ]
    thin = [
        c
        for c in running
        if c["roas_own"] is not None
        and c["break_even"]
        and c["break_even"] <= c["roas_own"] < 1.2 * c["break_even"]
    ]
    rec: list[str] = []
    if losers:
        worst = min(losers, key=lambda c: c["ads_profit"])
        rec.append(
            f"Xử lý trước: {_short(worst['name'])} đang lỗ {F.signed_money(worst['ads_profit'])}."
        )
        fallback = f"{_short(worst['name'])} có ROAS dưới hoà vốn nên đang lỗ."
    else:
        fallback = "Các chiến dịch đang chạy đều có lãi, nhưng biên trên hoà vốn còn mỏng."
    for c in strong:
        rec.append(
            f"Giữ {_short(c['name'])} (ROAS {F.ratio(c['roas_own'])} "
            f"so với hoà vốn {F.ratio(c['break_even'])}); "
            "tăng ngân sách chỉ khi Juli ước tính được lợi nhuận tăng thêm."
        )
    for c in thin:
        rec.append(
            f"Theo dõi {_short(c['name'])}: ROAS {F.ratio(c['roas_own'])} "
            f"chỉ hơi trên hoà vốn {F.ratio(c['break_even'])}; không tăng ngân sách."
        )
    stopped_loss = [
        c for c in camps if not c["running"] and c["ads_profit"] is not None and c["ads_profit"] < 0
    ]
    for c in stopped_loss:
        rec.append(
            f"Không bật lại {_short(c['name'])} (lỗ {F.signed_money(c['ads_profit'])} khi chạy)."
        )
    if not rec:
        rec.append("Giữ nguyên các chiến dịch.")
    blocks.append(B.explain("4. Juli gợi ý", rec))

    # 5 assumptions
    unknown = [c for c in camps if c["ads_profit"] is None]
    asm = [
        f"Nền: {base_phrase} ({F.window(a, b)}); chỉ đơn của sản phẩm chiến dịch quảng cáo.",
        "ROAS hoà vốn = AOV ÷ lợi nhuận mỗi đơn (sau phí, trước quảng cáo).",
        f"Chi phí đã biết: {inp.get('known_share_label') or '—'}.",
    ]
    if unknown:
        asm.append(
            "Chưa tính được lợi nhuận QC: "
            + ", ".join(_short(c["name"], 30) for c in unknown)
            + " (chưa rõ sản phẩm của chiến dịch)."
        )
    blocks.append(B.assumptions(asm))
    for bl in blocks:
        bl.hand_to(rules)
    facts = [" | ".join(r) for r in r1] + [" | ".join(r) for r in r2] + rec
    return Frame(
        blocks, rules, facts, "vấn đề chính của quảng cáo (một câu)", fallback, {"campaigns": camps}
    )


__all__ = ["build"]
