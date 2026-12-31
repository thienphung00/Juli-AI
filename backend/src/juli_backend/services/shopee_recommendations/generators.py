"""Candidate generators, one per card family (contract 12), driven by the Phân tích list.

``generate(env, critical)`` walks the critical items (``shopee_analytics.critical``); for each,
the kinds contract 8 allows for its metric are tried (``kinds.WIRING``), plus an opportunity
pass for the families no critical metric asks for (sale, gift, add-on, affiliate target, ads
add-product). A generator returns a :class:`Candidate` with initial inputs already fitted to
the floors (it shrinks a discount until no SKU is below its operating floor) or ``None``.
It reads the environment only; nothing is persisted.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from decimal import ROUND_CEILING, Decimal
from typing import Any

from juli_backend.services.ingest.item_ids import is_placeholder_item
from juli_backend.services.shopee_builder.engine.vn import vs_shopee
from juli_backend.services.shopee_profit.money import ZERO
from juli_backend.services.shopee_recommendations import config
from juli_backend.services.shopee_recommendations import listing as lst
from juli_backend.services.shopee_recommendations.env import RecoEnv
from juli_backend.services.shopee_recommendations.evaluate import (
    campaign_profile,
    current_commission_pct,
    evaluate,
)
from juli_backend.services.shopee_recommendations.kinds import KINDS, allowed_for_metric
from juli_backend.services.shopee_recommendations.model import Candidate

TOP_PRODUCTS_FOR_FLOW_ITEMS = 3
Gen = Callable[[RecoEnv, dict[str, Any] | None, str], list[Candidate]]


def _ceil_to(value: Decimal, step: int) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


def _gap(crit: dict[str, Any] | None) -> float | None:
    if not crit or crit.get("deviation_pct") is None:
        return None
    return max(-float(crit["deviation_pct"]), 0.0)


def _shop_aov(env: RecoEnv) -> Decimal | None:
    """The one AOV (D85.2): shop GMV ÷ shop đơn, the number every screen shows; ``None`` when
    the shop has no AOV (unknown, never a 0 that reads as a figure)."""
    return env.view.window_totals.aov


def _mk(
    kind: str,
    item: str | None,
    inputs: dict[str, Any],
    crit: dict[str, Any] | None,
    reason: str,
    wiring: str | None,
    **kw: Any,
) -> Candidate:
    return Candidate(
        kind=kind,
        items=(item,) if item else (),
        inputs=inputs,
        critical=None
        if crit is None
        else {
            k: crit.get(k)
            for k in (
                "id",
                "kind",
                "kpi",
                "level",
                "flow",
                "at_stake_per_day",
                "at_stake_per_month",
                "deviation_pct",
                "money_basis",
            )
        },
        reason=reason,
        wiring_key=wiring,
        gap_pct=_gap(crit),
        **kw,
    )


def _clean(env: RecoEnv, cand: Candidate) -> bool:
    """True when the candidate evaluates and has no operating-floor breach (a generator never
    proposes a change that breaks a floor)."""
    ev = evaluate(env, cand)
    return ev.refusal is None and not ev.breaches


# -------------------------------------------------------------------------- promotion


def _max_discount_pct(env: RecoEnv, item: str) -> float | None:
    caps = [f.max_discount_pct for f in env.floors(item).values() if f.max_discount_pct is not None]
    return None if not caps else float(min(caps))


def _current_discount_pct(env: RecoEnv, item: str) -> int:
    """How far below list the item already sells (percent, whole, the shallowest SKU)."""
    out = []
    for sku in env.skus_of(item):
        cur, listed = env.current_price(sku), env.list_price(sku)
        if cur and listed and listed > 0:
            out.append(max(int((listed - cur) / listed * 100), 0))
    return min(out) if out else 0


def gen_product_discount(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    """CTOR low: a discount a few points deeper than today's, inside the floor."""
    cap = _max_discount_pct(env, item)
    now = _current_discount_pct(env, item)
    top = now + config.DISCOUNT_TRY_PCT[-1]
    start = min(top, int(cap)) if cap is not None else now + config.DISCOUNT_TRY_PCT[0]
    for d in range(start, now + 2, -1):
        cand = _mk(
            "product_discount",
            item,
            {"discount_pct": d},
            crit,
            f"CTOR của sản phẩm thấp: giảm {d} % so với giá niêm yết (hiện {now} %), "
            f"trong giới hạn giá sàn.",
            "ctor",
        )
        ev = evaluate(env, cand)
        if ev.refusal:
            return []
        if not ev.breaches:
            return [cand]
    return []


def gen_price(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    """Margin under target / a SKU under its floor: raise the price to the floor (+ 2 %)."""
    need = Decimal(0)
    for sku in env.skus_of(item):
        cur, fl = env.current_price(sku), env.floor_price(item, sku)
        if cur and fl and cur < fl:
            need = max(need, fl * Decimal("1.02") / cur * 100)
    if need == 0:
        need = Decimal(105)
    pct = int(min(need.to_integral_value(rounding=ROUND_CEILING), Decimal(130)))
    cand = _mk(
        "price",
        item,
        {"new_price_pct": pct},
        crit,
        f"Biên dưới mục tiêu / giá khách trả dưới giá sàn: nâng giá lên {pct} % giá hiện tại.",
        "bien",
    )
    ev = evaluate(env, cand)
    return [] if ev.refusal else [cand]


# ---------------------------------------------------------------------------- voucher


def _qty(env: RecoEnv, item: str | None, days: int, per_day_orders: Decimal) -> int:
    q = max(int(math.ceil(float(per_day_orders) * days * 1.5)), 10)
    stock = env.stock(item) if item else None
    if stock is not None and stock > 0:
        q = min(q, max(int(stock * config.STOCK_SHARE_CAP), 1))
    return q


def gen_min_spend_voucher(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    aov = _shop_aov(env)
    if aov is None or aov <= 0:
        return []
    min_spend = _ceil_to(aov * Decimal("1.25"), config.VOUCHER_MIN_SPEND_STEP)
    per_day = Decimal(env.orders_of(item)) / env.window_days
    for share in (Decimal("0.05"), Decimal("0.04"), Decimal("0.03"), Decimal("0.02")):
        value = int(_ceil_to(min_spend * share, 1000))
        cand = _mk(
            "min_spend_voucher",
            item,
            {
                "value": value,
                "min_spend": int(min_spend),
                "quantity": _qty(env, item, config.VOUCHER_DAYS, per_day),
                "days": config.VOUCHER_DAYS,
            },
            crit,
            f"AOV thấp: voucher {value:,} đ cho đơn từ {int(min_spend):,} đ.",
            "aov",
        )
        if _clean(env, cand):
            return [cand]
    return []


def gen_review_voucher(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    aov = _shop_aov(env)
    if aov is None or aov <= 0:
        return []
    value = int(max(_ceil_to(aov * Decimal("0.02"), 1000), Decimal(1000)))
    per_day = Decimal(env.orders_of(item)) / env.window_days
    cand = _mk(
        "review_voucher",
        item,
        {
            "value": value,
            "min_spend": 0,
            "quantity": _qty(env, item, config.VOUCHER_DAYS, per_day),
            "days": config.VOUCHER_DAYS,
        },
        crit,
        f"CTOR thấp: voucher tri ân nhỏ {value:,} đ.",
        "ctor",
    )
    return [cand] if _clean(env, cand) else []


def gen_voucher_cap(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    """Margin under target: lower the value of the shop's live fixed-value voucher by 20 %."""
    # a voucher whose minimum spend was never read is "chưa đủ dữ liệu": no card, never a guess of 0
    live = [v for v in env.vouchers if v.value and v.value > 0 and v.min_spend is not None]
    if not live:
        return []
    v = max(live, key=lambda x: x.value or ZERO)
    new_value = int(
        max(((v.value or ZERO) * Decimal("0.8") / 1000).to_integral_value() * 1000, Decimal(1000))
    )
    base = {
        "value": int(v.value or 0),
        "min_spend": int(v.min_spend or 0),  # known here: unknown minimums are filtered above
        "max_value": None if v.max_value is None else int(v.max_value),
        "quantity": v.usage_limit,
        "voucher_id": v.voucher_id,
    }
    if new_value >= int(v.value or 0):
        return []
    cand = _mk(
        "voucher_cap",
        None,
        {
            "value": new_value,
            "min_spend": base["min_spend"],
            "quantity": v.usage_limit or 100,
            "days": config.VOUCHER_DAYS,
            "baseline": base,
        },
        crit,
        f"Biên dưới mục tiêu: giảm voucher từ {base['value']:,} đ xuống {new_value:,} đ.",
        "bien",
    )
    return [cand] if evaluate(env, cand).refusal is None else []


# ------------------------------------------------------------------------------ combo


def gen_bundle_deal(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    for t2, t3 in ((5, 8), (4, 6), (3, 5), (2, 3)):
        cand = _mk(
            "bundle_deal",
            item,
            {"tier2_pct": t2, "tier3_pct": t3},
            crit,
            f"AOV thấp: combo mua 2 giảm {t2} %, mua 3 giảm {t3} %.",
            "aov",
        )
        if _clean(env, cand):
            return [cand]
    return []


def gen_variation_set(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    for pct in (5, 4, 3):
        cand = _mk(
            "variation_set",
            item,
            {"set_size": 2, "set_discount_pct": pct},
            crit,
            f"AOV thấp: bán thêm bộ 2 món giảm {pct} %.",
            "aov",
        )
        if _clean(env, cand):
            return [cand]
    return []


def _top_price(env: RecoEnv, item: str) -> Decimal | None:
    """The highest known SKU price of an item; ``None`` when no SKU has one (not 0)."""
    prices = [p for p in (env.current_price(s) for s in env.skus_of(item)) if p is not None]
    return max(prices) if prices else None


def gen_add_on(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    """The add-on is the cheapest in-stock product of the shop with the best margin."""
    main_price = _top_price(env, item)
    best: tuple[Decimal, str] | None = None
    for other, pp in env.view.profit.products.items():
        if other == item or pp.margin_rate is None or env.stock(other) == 0:
            continue
        price = _top_price(env, other)
        if price is None or price <= 0 or (main_price and price > main_price * Decimal("0.6")):
            continue
        if best is None or pp.margin_rate > best[0]:
            best = (pp.margin_rate, other)
    if best is None:
        return []
    for off in (10, 8, 5):
        cand = _mk(
            "add_on",
            item,
            {"addon_discount_pct": off},
            crit,
            f"AOV thấp: mua kèm deal sốc, giảm {off} % cho món mua kèm.",
            "aov",
            extra={"addon_item": best[1]},
        )
        if _clean(env, cand):
            return [cand]
    return []


def gen_gift(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    cheapest: tuple[Decimal, str] | None = None
    for other in env.item_ids():
        if other == item:
            continue
        for sku in env.skus_of(other):
            c = env.proposed_item_cost(sku)
            if c and c.cogs is not None and (cheapest is None or c.cogs < cheapest[0]):
                cheapest = (c.cogs, other)
    if cheapest is None:
        return []
    aov = _shop_aov(env)
    if aov is None or aov <= 0:
        return []
    cand = _mk(
        "gift",
        item,
        {"min_spend": int(_ceil_to(aov * Decimal("1.3"), 10_000))},
        crit,
        "CTOR thấp: tặng quà nhỏ cho đơn từ mức tối thiểu.",
        "ctor",
        extra={"gift_item": cheapest[1]},
    )
    return [cand] if evaluate(env, cand).refusal is None else []


# ------------------------------------------------------------------------------- sale


def _sale(kind: str, env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    cap = _max_discount_pct(env, item)
    if cap is None or cap < 5:
        return []
    stock = env.stock(item)
    units = 20 if stock is None else max(min(int(stock * config.STOCK_SHARE_CAP), 200), 0)
    if units <= 0:
        return []
    for d in range(min(int(cap), 25 if kind == "flash_sale" else 20), 4, -1):
        cand = _mk(
            kind,
            item,
            {"discount_pct": d, "units": units, "slot_days": 1},
            crit,
            f"Sản phẩm bán ổn, còn dư giá sàn: {d} % trong "
            + ("khung Flash Sale của shop." if kind == "flash_sale" else "chương trình Shopee."),
            "sale",
        )
        if _clean(env, cand):
            return [cand]
    return []


def gen_flash_sale(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    return _sale("flash_sale", env, crit, item)


def gen_program_registration(
    env: RecoEnv, crit: dict[str, Any] | None, item: str
) -> list[Candidate]:
    return _sale("program_registration", env, crit, item)


# ---------------------------------------------------------------------------- affiliate


def gen_affiliate_commission(
    env: RecoEnv, crit: dict[str, Any] | None, item: str
) -> list[Candidate]:
    cur = current_commission_pct(env, item)
    new = Decimal(8) if cur is None else min(cur + 2, Decimal(30))
    new = new.quantize(Decimal("0.5"))
    for pct in (new, new - 1, new - 2):
        if pct <= 0:
            continue
        cand = _mk(
            "affiliate_commission",
            item,
            {"commission_pct": float(pct)},
            crit,
            f"Lượt xem từ liên kết thấp: hoa hồng chiến dịch mở rộng {pct} %.",
            "lien_ket" if crit and crit.get("cause", {}).get("stage") == "lien_ket" else "views",
        )
        ev = evaluate(env, cand)
        if ev.refusal is None and not ev.breaches:
            return [cand]
    return []


def gen_affiliate_target(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    partners = sorted(env.view.data.affiliate.partners, key=lambda p: -p.gmv)[:3]
    if not partners:
        return []
    cur = current_commission_pct(env, item)
    pct = float((cur or Decimal(8)) + 3)
    cand = _mk(
        "affiliate_target_campaign",
        item,
        {"commission_pct": pct},
        crit,
        "Chiến dịch liên kết chỉ định cho các nhà sáng tạo đang bán tốt.",
        "lien_ket",
        extra={"partners": [p.key for p in partners]},
    )
    ev = evaluate(env, cand)
    return [] if ev.refusal or ev.breaches else [cand]


# -------------------------------------------------------------------------------- ads


def _campaign_of(env: RecoEnv, item: str) -> str | None:
    for c in env.view.ads.campaigns:
        if item in c.products:
            return c.key
    return None


def _round1(x: Decimal) -> float:
    return float((x * 10).to_integral_value(rounding=ROUND_CEILING) / 10)


def roas_text(direct: Decimal, shopee: Decimal | None) -> str:
    """Owner #124 Q8: the card text reads like the screens -- "ROAS 3.99 (Shopee: 5.81)", our
    own-product ROAS with Shopee's all-credited one beside it when they differ (2 decimals)."""
    return vs_shopee("ROAS", direct, shopee, "ratio") or ""


def gen_ads_for_roas(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    """ROAS under break-even (the item's campaign): raise the target, remove the product, or
    pause a campaign that loses badly."""
    key = _campaign_of(env, item)
    prof = campaign_profile(env, key) if key else None
    if prof is None:
        return []
    out: list[Candidate] = []
    alloc = prof["alloc"]
    be = prof["break_even_roas"]
    roas = prof["roas_direct"]
    setting = env.setting_for(key)
    if be is not None and roas is not None and roas < be:
        new_target = _round1(be * Decimal(str(config.ROAS_TARGET_MARGIN)))
        before = setting.roas_target if setting else None
        if before is None or Decimal(str(new_target)) > before:
            out.append(
                _mk(
                    "ads_roas_target",
                    None,
                    {"roas_target": new_target},
                    crit,
                    f"{roas_text(roas, alloc.roas)} dưới điểm hoà vốn {be:.2f}: nâng ROAS mục "
                    f"tiêu lên {new_target}.",
                    "roas",
                    campaign_key=key,
                    extra={"magnitude_pct": 10.0} if before is None else {},
                )
            )
        if len(alloc.products) > 1:
            out.append(
                _mk(
                    "ads_remove_product",
                    item,
                    {},
                    crit,
                    "Sản phẩm này kéo ROAS của chiến dịch nhóm xuống dưới hoà vốn: gỡ khỏi nhóm.",
                    "roas",
                    campaign_key=key,
                )
            )
        if roas < be * Decimal("0.5"):
            out.append(
                _mk(
                    "ads_pause",
                    None,
                    {},
                    crit,
                    "ROAS chưa bằng một nửa điểm hoà vốn: tạm dừng chiến dịch.",
                    "bien",
                    campaign_key=key,
                )
            )
    if key and (setting is None or setting.purpose is None):
        out.append(
            _mk(
                "ads_purpose",
                None,
                {"purpose": "chuyen_doi"},
                crit,
                "Chiến dịch chưa có mục đích: đặt 'Chuyển đổi' để đánh giá theo ROAS.",
                "roas",
                campaign_key=key,
            )
        )
    return out


def gen_ads_budget(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    """Views low and the item's campaign earns above break-even: raise the daily budget 20 %."""
    key = _campaign_of(env, item)
    prof = campaign_profile(env, key) if key else None
    if prof is None or prof["break_even_roas"] is None or prof["roas_direct"] is None:
        return []
    if prof["roas_direct"] < prof["break_even_roas"] * Decimal("1.2"):
        return []
    setting = env.setting_for(key)
    base = setting.daily_budget if setting and setting.daily_budget else prof["spend_per_day"]
    new = int(_ceil_to(base * (1 + Decimal(config.ADS_BUDGET_STEP_PCT) / 100), 1000))
    return [
        _mk(
            "ads_budget",
            None,
            {"daily_budget": new},
            crit,
            f"Lượt xem thấp và ROAS trên hoà vốn: tăng ngân sách ngày lên {new:,} đ.",
            "views",
            campaign_key=key,
        )
    ]


def gen_ads_add_product(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    pp = env.product(item)
    if pp is None or pp.margin_rate is None or _campaign_of(env, item) is not None:
        return []
    target = env.margin_target_rate
    if target is not None and pp.margin_rate < target:
        return []
    best = None
    for c in env.view.ads.campaigns:
        prof = campaign_profile(env, c.key)
        if (
            prof
            and prof["break_even_roas"]
            and prof["roas_direct"]
            and prof["roas_direct"] >= prof["break_even_roas"] * Decimal("1.2")
            and len(c.products) >= 1
        ):
            best = c.key
            break
    if best is None:
        return []
    return [
        _mk(
            "ads_add_product",
            item,
            {},
            crit,
            "Sản phẩm có biên tốt chưa chạy quảng cáo: thêm vào chiến dịch nhóm đang có lãi.",
            "views",
            campaign_key=best,
        )
    ]


# ---------------------------------------------------------------------------- listing


def _listing_wiring(crit: dict[str, Any] | None, default: str) -> str:
    stage = ((crit or {}).get("cause") or {}).get("stage") or (crit or {}).get("kpi")
    return stage if stage in ("views", "ctr") else default


def _quote(items: Any) -> str:
    return ", ".join(f"“{k}”" for k in items)


def gen_title(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    """Lượt xem / CTR low: the title lacks a core keyword, has it beyond the visible characters,
    is over 100 characters or holds a banned term. A concrete new title from the product's own
    words and core keywords (``listing.propose_title``), never over 100 characters."""
    li = env.listings.get(item)
    if li is None or not li.title:
        return []
    core = [k.keyword for k in li.core()]
    prop = lst.propose_title(li.title, core, env.banned_terms)
    if prop is None:
        return []
    b = prop.before
    parts = []
    if b.missing:
        parts.append(f"thiếu từ khoá Chính {_quote(b.missing)}")
    if b.late:
        parts.append(f"từ khoá {_quote(b.late)} nằm sau {config.TITLE_VISIBLE_CHARS} ký tự đầu")
    if b.too_long:
        parts.append(f"tiêu đề dài {b.chars} ký tự (tối đa {config.MAX_TITLE_CHARS})")
    if prop.banned_removed:
        parts.append(f"có từ không được dùng {_quote(prop.banned_removed)}")
    wiring = _listing_wiring(crit, "views")
    lead = "Tỉ lệ bấm thấp" if wiring == "ctr" else "Lượt xem từ tìm kiếm có thể bị giới hạn"
    notes = []
    if prop.unplaced:
        notes.append(
            f"Chưa xếp được {_quote(prop.unplaced)} vào {config.TITLE_VISIBLE_CHARS} ký tự đầu."
        )
    cand = _mk(
        "title",
        item,
        {"title": prop.title},
        crit,
        f"{lead}: {'; '.join(parts)}. Tiêu đề mới {len(prop.title)} ký tự.",
        wiring,
        extra={
            "current_title": li.title,
            "core": core,
            "proposal": prop.json(),
            "notes": notes,
        },
    )
    if cand.gap_pct is None:
        cand.gap_pct = min(100.0, 100.0 * b.issue_count / max(len(core), 1)) if core else 15.0
    return [cand]


def gen_keyword(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    """Lượt xem low: a "Phụ" keyword with clearly more searches than the weakest "Chính" one
    (or a free "Chính" slot): promote it, within the five-keyword limit."""
    li = env.listings.get(item)
    if li is None:
        return []
    prop = lst.propose_keywords(li, env.banned_terms)
    if prop is None:
        return []
    cand = _mk(
        "keyword",
        item,
        {
            "promote": prop.promote.keyword,
            "demote": None if prop.demote is None else prop.demote.keyword,
        },
        crit,
        prop.reason,
        _listing_wiring(crit, "views"),
        extra={"core_before": list(prop.core_before), "proposal": prop.json()},
    )
    if cand.gap_pct is None:
        cand.gap_pct = 40.0
    return [cand]


def _cover_text(li: lst.Listing, size: lst.UnitPrice | None) -> str:
    head = li.core()[:1]
    bits = ["sản phẩm chiếm phần lớn khung hình trên nền sáng, đơn giản"]
    if head:
        bits.append(f"nhìn là biết đây là “{head[0].keyword}”")
    if size is not None:
        bits.append(f"ghi rõ quy cách {size.size_text}")
    return "Ảnh bìa mới: " + ", ".join(bits) + ". Giữ nguyên các ảnh còn lại."


def gen_cover_image(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    """CTR low: change the cover (the first image). Advisory: says what the new cover should
    show; read back by the cover's URL changing in the next listing snapshot."""
    li = env.listings.get(item)
    if li is None or not li.cover_url or crit is None:
        return []
    size = lst.unit_price(li.title or "", li.price)
    dev = crit.get("deviation_pct")
    why = f" ({abs(dev):.0f} % so với mức tham chiếu)" if dev is not None else ""
    return [
        _mk(
            "cover_image",
            item,
            {},
            crit,
            f"Tỉ lệ bấm (CTR) thấp{why}: đổi ảnh bìa để khách bấm vào nhiều hơn.",
            _listing_wiring(crit, "ctr"),
            extra={
                "cover_url": li.cover_url,
                "image_count": li.image_count,
                "before_text": f"Ảnh bìa hiện tại (ảnh 1 trong {li.image_count}): {li.cover_url}",
                "after_text": _cover_text(li, size),
            },
        )
    ]


def gen_price_display(env: RecoEnv, crit: dict[str, Any] | None, item: str) -> list[Candidate]:
    """CTR low and the title states a size: show the price per unit (per 100 ml / 100 g / piece)
    on the cover. Advisory; read back like the cover (its URL changes)."""
    li = env.listings.get(item)
    if li is None or not li.cover_url or crit is None or li.price is None:
        return []
    size = lst.unit_price(li.title or "", li.price)
    if size is None:
        return []
    line = size.line(li.price)
    return [
        _mk(
            "price_display",
            item,
            {},
            crit,
            f"Tỉ lệ bấm (CTR) thấp: ghi đơn giá ({lst.vnd(size.per_price)} mỗi {size.per_label}) "
            "lên ảnh bìa để khách so giá dễ hơn.",
            _listing_wiring(crit, "ctr"),
            extra={
                "cover_url": li.cover_url,
                "image_count": li.image_count,
                "before_text": f"Giá bán hiện tại {lst.vnd(li.price)} cho {size.size_text}; "
                "ảnh bìa chưa nêu đơn giá.",
                "after_text": f"Ghi thêm lên ảnh bìa: “{line}”.",
                "line": line,
            },
        )
    ]


# ------------------------------------------------------------------------- dispatcher

#: kind -> (generator, needs a product)
GENERATORS: dict[str, tuple[Gen | Callable[..., list[Candidate]], bool]] = {
    "product_discount": (gen_product_discount, True),
    "price": (gen_price, True),
    "min_spend_voucher": (gen_min_spend_voucher, True),
    "review_voucher": (gen_review_voucher, True),
    "voucher_cap": (gen_voucher_cap, False),
    "bundle_deal": (gen_bundle_deal, True),
    "variation_set": (gen_variation_set, True),
    "add_on": (gen_add_on, True),
    "gift": (gen_gift, True),
    "flash_sale": (gen_flash_sale, True),
    "program_registration": (gen_program_registration, True),
    "affiliate_commission": (gen_affiliate_commission, True),
    "affiliate_target_campaign": (gen_affiliate_target, True),
    "ads_budget": (gen_ads_budget, True),
    "ads_roas_target": (gen_ads_for_roas, True),
    "ads_pause": (gen_ads_for_roas, True),
    "ads_remove_product": (gen_ads_for_roas, True),
    "ads_purpose": (gen_ads_for_roas, True),
    "ads_add_product": (gen_ads_add_product, True),
    "title": (gen_title, True),
    "keyword": (gen_keyword, True),
    "cover_image": (gen_cover_image, True),
    "price_display": (gen_price_display, True),
}


def _key(c: Candidate) -> tuple[Any, ...]:
    return (c.kind, c.items, c.campaign_key)


def generate(env: RecoEnv, critical: dict[str, Any], *, bottleneck: bool = True) -> list[Candidate]:
    """All candidates for the shop, deduplicated by (kind, product, campaign).

    ``bottleneck=False`` leaves out the bottleneck path, the cards a critical metric asks for
    (D690: on a shop switched to the engine's card sync those are the engine's); the opportunity,
    listing and KOL passes, which need no critical metric, run either way."""
    out: dict[tuple[Any, ...], Candidate] = {}
    ranked_items = [i for i in env.item_ids() if env.orders_of(i) >= config.MIN_PRODUCT_ORDERS]
    top = ranked_items[:TOP_PRODUCTS_FOR_FLOW_ITEMS]

    def add(cands: list[Candidate], only: set[str] | None = None) -> None:
        ads_ok = only is not None and any(k.startswith("ads_") for k in only)
        for c in cands:
            if (
                only is not None
                and c.kind not in only
                and not (ads_ok and c.kind.startswith("ads_"))
            ):
                continue
            if on_placeholder(c):
                continue  # an ingest placeholder ("sku:…") is no listing: never a card on it
            if c.item and (env.locked.get(c.item) or env.stock(c.item) == 0):
                continue
            if env.stock_stopped and any(i in env.stock_stopped for i in c.items):
                continue  # P100 Part S: every variation of the product is "Ngừng theo dõi"
            if env.excluded and (
                any(i in env.excluded for i in c.items)
                or any(c.extra.get(k) in env.excluded for k in ("addon_item", "gift_item"))
            ):
                continue  # P92 B-1: an excluded listing gets no card, nor is it a partner in one
            out.setdefault(_key(c), c)

    for crit in critical.get("items", []) if bottleneck else ():
        stage = (crit.get("cause") or {}).get("stage") or crit.get("kpi")
        wanted = {k for k in crit.get("change_kinds", []) if k in KINDS}
        wanted |= {k for k in allowed_for_metric(stage) if k in KINDS} if not wanted else set()
        if not wanted:
            continue
        pid = crit.get("product_id")
        products = [pid] if pid else top
        for item in products:
            if item is None or env.orders_of(item) < config.MIN_PRODUCT_ORDERS:
                continue
            ran: set[Callable[..., Any]] = set()
            for kind in sorted(wanted):
                gen, needs_item = GENERATORS[kind]
                if gen in ran:
                    continue  # one ads generator emits several kinds
                ran.add(gen)
                if needs_item or item:
                    add(gen(env, crit, item) if needs_item else gen(env, crit, item), wanted)
    # opportunity pass: families no critical metric asks for
    for n, item in enumerate(ranked_items[:5]):
        add(
            gen_flash_sale(env, None, item)
            if n == 0
            else gen_program_registration(env, None, item)
            if n == 1
            else []
        )
        add(gen_ads_add_product(env, None, item))
        add(gen_affiliate_target(env, None, item))
    # the listing audit needs no critical metric: a missing / late core keyword is its own cause
    for item in env.listing_item_ids()[: config.LISTING_OPPORTUNITY_PRODUCTS]:
        add(gen_title(env, None, item))
        add(gen_keyword(env, None, item))
    # KOL cards (P91 D-9): one per creator, from the creators' own numbers
    from juli_backend.services.shopee_recommendations import kol_cards

    add(kol_cards.generate(env))
    return list(out.values())


#: Kinds the daily job builds outside :data:`GENERATORS` (one pass over the whole shop).
SHOP_PASS_KINDS: frozenset[str] = frozenset({"affiliate_sample", "affiliate_invite"})

NO_SPEC_BUILDER = "no_generator_for_kind"
PLACEHOLDER_ITEM = "placeholder_item"
NEEDS_A_PRODUCT = "kind_needs_a_product"
NOTHING_FOUND = "generator_returned_none"


def on_placeholder(c: Candidate) -> bool:
    """Does ``c`` touch an ingest placeholder item (``sku:…``): one of its products or a partner
    product? Such a candidate is never a card, option or suggestion."""
    partners = (c.extra.get(k) for k in ("addon_item", "gift_item"))
    return any(is_placeholder_item(i) for i in (*c.items, *partners))


def has_spec_builder(kind: str) -> bool:
    """Does the daily job have a spec builder (a generator) for ``kind``? A kind without one
    (a builder-only kind such as a new campaign or keywords) is never a generated card."""
    return kind in GENERATORS or kind in SHOP_PASS_KINDS


def _targets(env: RecoEnv, c: Candidate, item: str) -> bool:
    """Is ``c`` about ``item``: one of its products, a partner product, or -- for a campaign
    kind -- the campaign the product is advertised in."""
    if item in c.items or item in {str(c.extra.get(k)) for k in ("addon_item", "gift_item")}:
        return True
    if KINDS[c.kind].subject_type == "campaign" and c.campaign_key is not None:
        return c.campaign_key == _campaign_of(env, item)
    return False


def candidates_for(
    env: RecoEnv, pool: list[Candidate], kind: str, item: str | None
) -> tuple[list[Candidate], str]:
    """The daily job's candidates of exactly ``kind`` (for ``item`` when given): those of the daily
    generation (``pool`` = ``service.build_candidates``) first, else the kind's own generator --
    the one the daily job calls -- with the acceptance defaults. Never a candidate of another kind:
    one generator emits several ads kinds, and its first candidate is not the kind asked for.
    Returns (candidates, source | reason); the reason is a stable code when the list is empty.
    A generator error propagates (the caller names it)."""
    if kind not in KINDS:
        return [], NO_SPEC_BUILDER
    if is_placeholder_item(item):
        return [], PLACEHOLDER_ITEM

    def mine(cands: list[Candidate]) -> list[Candidate]:
        out = [c for c in cands if c.kind == kind and not on_placeholder(c)]
        return [c for c in out if _targets(env, c, item)] if item else out

    got = mine(pool)
    if got:
        return got, "engine_run"
    if not has_spec_builder(kind):
        return [], NO_SPEC_BUILDER
    if kind in SHOP_PASS_KINDS:
        from juli_backend.services.shopee_recommendations import kol_cards

        fresh = kol_cards.generate(env)
    else:
        gen, needs_item = GENERATORS[kind]
        if needs_item and not item:
            return [], NEEDS_A_PRODUCT
        fresh = gen(env, None, item or "")
    got = mine(fresh)
    if not got:
        return [], NOTHING_FOUND
    from juli_backend.services.shopee_recommendations.service import apply_acceptance_defaults

    for c in got:
        apply_acceptance_defaults(env, c)
    return got, "generator"
