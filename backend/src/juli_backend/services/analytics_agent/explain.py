"""T4 / owner #124 Q9: "giải thích thẻ này" explains ONE card from its STORED forecast.

No recompute.

``explain(card)`` turns the stored result block of a card (``result_store`` block: ``forecast/2``,
``option``, ``core``, ``as_of``, ``engine_version``, F3 ``evidence_levels`` when the result has
them) into a structured dict; ``render_vi`` writes it in Vietnamese (code, never the model):

1. base: the 30 days (with dates) the figures stand on,
2. drivers: each with its value and the evidence level + sample size,
3. cost: per use x expected uses = total (``result.cost.offers``),
4. range: low - high and what widens it,
5. assumptions.

A card that is not estimable reads "—" and its reason (#151). The model writes at most
one lead sentence with no number of its own (``lead_ok``). Pure: no I/O besides ``run_explain``'s
card lookup through the engine port.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from juli_backend.services.analytics_agent import fmt
from juli_backend.services.shopee_recommendations import result_store

CODE_RX = re.compile(r"\bJC-\d{4}-\d{3,}(?:-V[1-9])?\b", re.I)
BASE_DAYS = 30
NOT_FOUND_VI = "Juli không tìm thấy thẻ này trong shop của bạn."
NO_CARD_VI = "Bạn mở một thẻ hoặc gửi mã thẻ (ví dụ JC-2611-0001) để Juli giải thích."
LEAD_FALLBACK_VI = "Đây là cách Juli tính cho thẻ này, theo số liệu đã lưu cùng thẻ."
#: how a stored result's evidence reads (``OptionResult.basis``; F3 levels reuse these words)
BASIS_VI = {
    "measured": "đo từ chính shop",
    "product_history": "lịch sử của sản phẩm",
    "shop": "số liệu cả shop",
    "pooled": "số liệu gộp nhiều shop",
    "prior": "mặc định của Juli",
    "not_estimable": "chưa đủ dữ liệu",
}
DRIVER_VI = {"views": "Lượt xem", "ctr": "CTR", "ctor": "CTOR", "aov": "AOV"}
_METRIC_VI = {"gmv": "GMV", "orders": "Đơn", "profit": "Lợi nhuận"}
_RANGE_METRICS = ("profit", "gmv", "orders")


def _m(v: float | None) -> str:  # the one local fmt call: money
    return fmt.value("gmv", v)


def _n(v: float | None) -> str:  # a count
    return fmt.value("orders", v)


def code_in(text: str | None) -> str | None:
    """The card code written in ``text`` (``JC-2611-0196``, a version code keeps its card)."""
    m = CODE_RX.search(text or "")
    return None if m is None else re.sub(r"-V[1-9]$", "", m.group(0).upper())


def _block_of(card: dict[str, Any]) -> dict[str, Any] | None:
    n = int(card.get("version") or 1)
    return result_store.version_result(card, n) or result_store.version_result(card, 1)


def _basis_vi(basis: Any) -> str:
    return BASIS_VI.get(str(basis), str(basis)) if basis else "mặc định của Juli"


def _levels(block: dict[str, Any]) -> dict[str, tuple[str, int | None]]:
    """F3 ``evidence_levels`` -> metric -> (level, sample size); {} on a result without them.
    Accepts ``{metric: {level, n}}`` or ``[{metric, level, n}]``."""
    raw = block.get("evidence_levels") or (block.get("forecast") or {}).get("evidence_levels")
    rows = (
        [{"metric": k, **v} for k, v in raw.items() if isinstance(v, dict)]
        if isinstance(raw, dict)
        else [r for r in raw or [] if isinstance(r, dict)]
    )
    out: dict[str, tuple[str, int | None]] = {}
    for r in rows:
        n = r.get("n", r.get("sample"))
        out[str(r.get("metric"))] = (str(r.get("level") or ""), None if n is None else int(n))
    return out


def _base(block: dict[str, Any], fc: dict[str, Any]) -> dict[str, Any]:
    through = fc.get("data_through") or block.get("data_through") or block.get("as_of")
    end = date.fromisoformat(str(through)[:10]) if through else None
    cov = fc.get("coverage") or {}
    return {
        "from": None if end is None else (end - timedelta(days=BASE_DAYS - 1)).isoformat(),
        "to": None if end is None else end.isoformat(),
        "days": BASE_DAYS,
        "days_with_data": cov.get("days_with_data"),
        "window_days": cov.get("window_days"),
        "card_days": (block.get("own") or {}).get("days") or fc.get("days"),
    }


def _metrics(block: dict[str, Any], fc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """gmv / orders / profit: hien_tai, du_kien, low, high over the card's days. A result with no
    ``forecast`` (an old engine) reads its wire ``detail`` columns."""
    out: dict[str, dict[str, Any]] = {}
    m = fc.get("metrics") or {}
    detail = (block.get("option") or {}).get("detail") or {}
    for k in _RANGE_METRICS:
        row = m.get(k)
        if row and row.get("du_kien") is not None:
            out[k] = {key: row.get(key) for key in ("hien_tai", "du_kien", "low", "high")}
        elif detail.get("likely"):
            out[k] = {
                "hien_tai": (detail.get("before") or {}).get(k),
                "du_kien": (detail.get("likely") or {}).get(k),
                "low": (detail.get("low") or {}).get(k),
                "high": (detail.get("high") or {}).get(k),
            }
    return out


def _drivers(block: dict[str, Any]) -> list[dict[str, Any]]:
    opt = block.get("option") or {}
    levels = _levels(block)
    basis = block.get("basis") or opt.get("basis")
    out = []
    for d in opt.get("drivers_pct") or [{"metric": m, "pct": None} for m in opt.get("drivers", [])]:
        key = str(d.get("metric"))
        level, n = levels.get(key, (str(basis or ""), None))
        out.append(
            {
                "metric": key,
                "label": DRIVER_VI.get(key, d.get("label") or key),
                "pct": d.get("pct"),
                "level": level or None,
                "level_vi": _basis_vi(level or None),
                "n": n,
                "f3": key in levels,
            }
        )
    return out


def _cost(block: dict[str, Any]) -> dict[str, Any]:
    cost = (block.get("option") or {}).get("cost") or {}
    total = cost.get("total", block.get("cost_total"))
    offers = [
        {
            "label": o.get("label"),
            "per_use": o.get("per_use"),
            "uses": o.get("expected_uses"),
            "total": o.get("total"),
        }
        for o in cost.get("offers") or []
    ]
    return {"total": total, "offers": offers, "fixed": cost.get("fixed")}


def _widens(block: dict[str, Any], fc: dict[str, Any], base: dict[str, Any]) -> list[str]:
    why: list[str] = []
    if str(block.get("basis") or "") == "prior":
        why.append("Juli đang dùng mặc định, chưa đo được từ shop của bạn")
    low_n = [d for d in _drivers(block) if d["n"] is not None and d["n"] < 30]
    if low_n:
        why.append("mẫu nhỏ ở " + ", ".join(f"{d['label']} (n={d['n']})" for d in low_n))
    dwd, win = base.get("days_with_data"), base.get("window_days")
    if dwd and win and dwd < win:
        why.append(f"chỉ có {dwd}/{win} ngày có dữ liệu")
    if fc.get("within_noise"):
        why.append("mức thay đổi nhỏ hơn dao động bình thường của shop")
    return why


def _assumptions(block: dict[str, Any], fc: dict[str, Any], base: dict[str, Any]) -> list[str]:
    out = []
    if base["to"]:
        d = date.fromisoformat(base["to"])
        out.append(f"Số liệu đến hết {fmt.day(d)}; Juli không tính lại khi bạn hỏi.")
    out.append(f"Giữ nguyên nhịp bán của {BASE_DAYS} ngày gần nhất, không có biến động ngoài thẻ.")
    out += [str(n) for n in (block.get("option") or {}).get("notes") or []][:3]
    for o in ((block.get("option") or {}).get("cost") or {}).get("offers") or []:
        tk = o.get("takeup")
        if tk:
            src = "đo từ shop" if tk.get("basis") == "measured" else _basis_vi(tk.get("basis"))
            out.append(
                f"Tỷ lệ dùng ưu đãi {o.get('label')}: {fmt.decimal(100 * tk['rate'], 1)} % ({src})."
            )
    ev = block.get("engine_version")
    if not str(ev or "").endswith("card-result/2"):
        out.append("Kết quả này được lưu bằng phiên bản tính cũ; Juli cập nhật khi làm mới thẻ.")
    return out


def explain(card: dict[str, Any]) -> dict[str, Any]:
    """The structured explanation of a stored card (see the module docstring)."""
    head = {
        "ok": True,
        "code": card.get("code"),
        "title": card.get("title"),
        "kind": card.get("change_kind") or card.get("kind"),
    }
    block = _block_of(card)
    if block is None:
        return {**head, "estimable": False, "reason_vi": "Thẻ chưa có kết quả được lưu"}
    fc = block.get("forecast") or {}
    if not block.get("estimable"):
        reason = (fc.get("reason_text") or (block.get("option") or {}).get("reason_text")) or None
        return {**head, "estimable": False, "reason_vi": reason}
    base = _base(block, fc)
    return {
        **head,
        "estimable": True,
        "basis_vi": _basis_vi(block.get("basis")),
        "base": base,
        "metrics": _metrics(block, fc),
        "drivers": _drivers(block),
        "cost": _cost(block),
        "widens": _widens(block, fc, base),
        "assumptions": _assumptions(block, fc, base),
    }


def render_vi(x: dict[str, Any]) -> list[str]:
    """The seller's lines, every number formatted by code."""
    title = f"{x.get('code') or ''} {x.get('title') or ''}".strip()
    if not x.get("estimable"):
        reason = x.get("reason_vi")
        # owner #151: "—" and the short reason, no "ước tính"
        return [f"{title}: — {str(reason).rstrip('.')}." if reason else f"{title}: —"]
    b = x["base"]
    lines = [title]
    if b["from"]:
        span = f"{fmt.day(date.fromisoformat(b['from']))} - {fmt.day(date.fromisoformat(b['to']))}"
        cov = (
            f", {b['days_with_data']}/{b['window_days']} ngày có dữ liệu"
            if b["days_with_data"] and b["window_days"]
            else ""
        )
        lines.append(f"1. Cơ sở: {b['days']} ngày gần nhất ({span}{cov}).")
    else:
        lines.append(f"1. Cơ sở: {b['days']} ngày gần nhất.")
    nd = f" (quy theo {b['card_days']} ngày của thẻ)" if b.get("card_days") else ""
    now = [
        f"{_METRIC_VI[k]} {(_n if k == 'orders' else _m)(v['hien_tai'])}"
        for k, v in x["metrics"].items()
        if v.get("hien_tai") is not None
    ]
    if now:
        lines.append("   Hiện tại" + nd + ": " + ", ".join(now) + ".")
    lines.append("2. Yếu tố tác động:")
    for d in x["drivers"] or []:
        pct = (
            ""
            if d["pct"] is None
            else f" {'+' if d['pct'] >= 0 else '−'}{fmt.decimal(abs(d['pct']), 1)} %"
        )
        n = "" if d["n"] is None else f", n={d['n']}"
        lines.append(f"   - {d['label']}{pct} (căn cứ: {d['level_vi']}{n}).")
    if not x["drivers"]:
        lines.append(f"   - Căn cứ: {x['basis_vi']}.")
    c = x["cost"]
    lines.append("3. Chi phí:")
    for o in c["offers"]:
        lines.append(
            f"   - {o['label']}: {_m(o['per_use'])} x {_n(o['uses'])} lượt = {_m(o['total'])}."
        )
    if not c["offers"] or (c.get("fixed") or 0) > 0:
        lines.append(f"   - Tổng chi phí: {_m(c['total'])}.")
    elif len(c["offers"]) > 1:
        lines.append(f"   - Tổng chi phí: {_m(c['total'])}.")
    lines.append("4. Khoảng dự kiến:")
    for k, v in x["metrics"].items():
        if v.get("low") is None or v.get("high") is None:
            continue
        f = _n if k == "orders" else _m
        lines.append(
            f"   - {_METRIC_VI[k]}: {f(v['low'])} - {f(v['high'])} (dự kiến {f(v['du_kien'])})."
        )
    if x["widens"]:
        lines.append("   Khoảng rộng hơn vì: " + "; ".join(x["widens"]) + ".")
    lines.append("5. Giả định:")
    lines += [f"   - {a}" for a in x["assumptions"]]
    return lines


def lead_ok(text: str) -> bool:
    """The model's one lead sentence: one sentence, no digit (no number of its own)."""
    t = text.strip()
    return (
        bool(t)
        and len(t) <= 220
        and not re.search(r"\d", t)
        and len(re.findall(r"[.!?](\s|$)", t)) <= 1
    )


LEAD_SYSTEM = (
    "Bạn là Juli. Viết ĐÚNG MỘT câu tiếng Việt, không có chữ số nào, giới thiệu lời giải thích "
    "bên dưới cho một thẻ đề xuất của người bán Shopee. Không nêu số liệu."
)


async def run_explain(
    *, text: str | None, open_card: str | None, engine: Any, llm: Any, emit: Any
) -> tuple[str, float]:
    """Emit the explanation of the named / open card. Returns (stop reason, LLM cost)."""
    code = code_in(text) or code_in(open_card)
    if code is None:
        await emit({"type": "text_delta", "text": NO_CARD_VI})
        return "data_answer", 0.0
    got: dict[str, Any] = (
        await engine.stored_card(code)
        if engine is not None and hasattr(engine, "stored_card")
        else {"ok": False}
    )
    if not got.get("ok"):
        await emit({"type": "text_delta", "text": NOT_FOUND_VI})
        return "data_answer", 0.0
    x = explain({**got["card"], "code": got["card"].get("code") or code})
    cost = 0.0
    lead = LEAD_FALLBACK_VI
    try:
        said, usage = await llm.text(LEAD_SYSTEM, f"Thẻ: {x.get('title')}")
        cost = usage.cost_usd
        if lead_ok(said):
            lead = said.strip()
    except Exception:  # the lead is decoration; the explanation stands without it
        pass
    await emit({"type": "text_delta", "text": "\n".join([lead, *render_vi(x)])})
    return "data_answer", cost


__all__ = ["code_in", "explain", "lead_ok", "render_vi", "run_explain"]
