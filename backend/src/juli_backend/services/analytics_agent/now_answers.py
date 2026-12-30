"""B2 (2026-12-08): Chat answers the stock and the market price with the screens' own numbers.

- Stock ("cần nhập thêm", "bán / ngày", "còn bán được", "hết hàng"): `DataPort.stock_needs` is
  `stock_alert.restock.shop_needs` grouped as `restock.to_json`, the block Kế hoạch's "Tồn kho"
  shows. A named product gets its own figures (its variations when it has several); the shop
  question lists the products that run out within `LEAD_DAYS + COVER_DAYS` or need stock, soonest
  first. Unknown = "—", never 0. A stock-out is said, never a card.
- Market price (Shopee, a named product): `DataPort.market_price` is `market_price.seller_view`:
  median and average per unit, the similar listings' count, the unit, the keyword, the capture
  date ("cũ" when stale, still shown) and the seller's own price against them. Nothing else.

- Top searched keywords (SCA-U2, C15): `DataPort.sc_keywords` = the shop's stored Top Từ Khóa of
  its latest read, per L1 category (`sc_keyword_snapshots`). The keyword and its `search_cnt` as
  read, in `rank` order, with the read date; a named category alone, otherwise each read category
  (at most `MAX_CATEGORIES`). The data has no growth figure, so none is claimed.

Every figure is rendered by code (`fmt`); no model is asked and no card is built.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from juli_backend.services.analytics_agent import fmt, step4
from juli_backend.services.analytics_agent.lookup import NO_FIGURE_VI
from juli_backend.services.analytics_agent.types import DataPort
from juli_backend.services.analytics_agent.windows import fold
from juli_backend.services.metrics.registry import METRICS
from juli_backend.services.stock_alert.restock import COVER_DAYS, LEAD_DAYS

NO_STOCK_VI = "Juli chưa có số liệu tồn kho."
NO_STOCK_PRODUCT_VI = "Juli chưa có số liệu tồn kho của sản phẩm này."
NO_MARKET_VI = "Chưa có dữ liệu giá thị trường."
NO_FRESHNESS_VI = "Juli chưa có số liệu của shop."
NONE_RUNNING_OUT_VI = "Chưa có sản phẩm nào sắp hết hàng hoặc cần nhập thêm."
MAX_PRODUCTS = 5
MAX_CARDS = 8
HORIZON_DAYS = LEAD_DAYS + COVER_DAYS
STALE_VI = "cũ"
#: SCA-U2 (D743, owner): the keyword answer's fixed words
KEYWORDS_TITLE_VI = "Từ khoá tìm kiếm nhiều nhất"
KEYWORDS_COLUMN_VI = "Lượt tìm kiếm"
KEYWORDS_READ_ON_VI = "Đọc ngày {day}"
KEYWORDS_LABEL_VI = "từ khoá tìm kiếm"
MAX_CATEGORIES = 3

#: the registry's own labels (Bán / ngày, Còn bán được (ngày), Hết hàng khoảng, Cần nhập thêm)
_PER_DAY = METRICS["units_per_day"].label_vi
_DAYS_LEFT = METRICS["days_left"].label_vi
_RUNS_OUT = METRICS["runs_out_on"].label_vi
_NEED = METRICS["restock_units"].label_vi


def _day_vi(iso: str | None) -> str:
    return fmt.NODATA if not iso else f"{date.fromisoformat(iso):%d/%m}"


def _units(v: float | None) -> str:
    return fmt.count(v)


def _detail(x: dict[str, Any]) -> str:
    """One line of a product's / variation's figures, every one named; unknown = "—"."""
    days = x.get("days_left")
    return " · ".join(
        (
            f"Tồn {_units(x.get('stock'))}",
            f"{_PER_DAY} {_units(x.get('per_day'))}",
            f"{_DAYS_LEFT} {fmt.NODATA if days is None else fmt.integer(days)}",
            f"{_RUNS_OUT} {_day_vi(x.get('runs_out_on'))}",
        )
    )


def _row(label: str, x: dict[str, Any], item_id: str | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {
        "label_vi": label,
        "value_vi": f"{_NEED} {_units(x.get('need'))}",
        "detail_vi": _detail(x),
    }
    if item_id:
        row["item_id"] = item_id
        row["link"] = {"kind": "product", "item_id": item_id}
    return row


def _sku_label(s: dict[str, Any]) -> str:
    return str(s.get("variation_name") or s.get("sku_code") or s.get("model_id") or "—")


def soonest(products: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The products that run out within `LEAD_DAYS + COVER_DAYS` days or need stock, soonest
    first (a stock-out, then the nearest day, then the bigger need), at most `MAX_PRODUCTS`."""

    def due(p: dict[str, Any]) -> bool:
        days, need = p.get("days_left"), p.get("need")
        return (days is not None and days <= HORIZON_DAYS) or (need is not None and need > 0)

    def key(p: dict[str, Any]) -> tuple[int, int]:
        days = p.get("days_left")
        return (days if days is not None else 10**9, -(p.get("need") or 0))

    return sorted((p for p in products if due(p)), key=key)[:MAX_PRODUCTS]


def _figure(x: dict[str, Any]) -> dict[str, Any]:
    keys = ("stock", "per_day", "days_left", "runs_out_on", "need")
    return {k: x.get(k) for k in keys}


def stock_figures(products: list[dict[str, Any]]) -> dict[str, Any]:
    """Step 4's `stock` figures: the products shown, in the reader's own names and values."""
    return {
        "frame": "stock",
        "lead_days": LEAD_DAYS,
        "cover_days": COVER_DAYS,
        "products": [
            {
                "product_id": p["product_id"],
                "name": p["name"],
                **_figure(p),
                "skus": [{"label": _sku_label(s), **_figure(s)} for s in p["skus"]],
            }
            for p in products
        ],
    }


def _answer(title: str, latest: date, rows: list[dict[str, Any]], lead: str) -> dict[str, Any]:
    return {
        "type": "data_answer",
        "kind": "top_products",  # the UI's list kind (label, value, detail, link)
        "title_vi": title,
        "window_vi": "Hôm nay",
        "fresh_vi": f"Số liệu đến hết {latest:%d/%m}",
        "rows": rows,
        "lead_vi": lead,
    }


def _no_data(text: str) -> dict[str, Any]:
    return {"type": "label", "stop_reason": "data_missing", "text_vi": text, "detail_vi": None}


def _lead(p: dict[str, Any]) -> str:
    need = p.get("need")
    days = p.get("days_left")
    return (
        f"{p['name']}: {_NEED.lower()} {_units(need)}"
        f", {_PER_DAY.lower()} {_units(p.get('per_day'))}"
        f", {_DAYS_LEFT.lower()} {fmt.NODATA if days is None else fmt.integer(days)}"
        f", {_RUNS_OUT.lower()} {_day_vi(p.get('runs_out_on'))}."
    )


async def stock_answer(data: DataPort, item_id: str | None, latest: date) -> list[dict[str, Any]]:
    """The stock answer: the named product's figures (and its variations when it has several),
    or the shop's products that run out soonest. One "no data" line when the reader has none."""
    products = await data.stock_needs()
    if not products:
        return [_no_data(NO_STOCK_VI)]
    if item_id:
        p = next((x for x in products if str(x["product_id"]) == str(item_id)), None)
        if p is None:
            return [_no_data(NO_STOCK_PRODUCT_VI)]
        rows = [_row(str(p["name"]), p, str(p["product_id"]))]
        if len(p["skus"]) > 1:
            rows += [_row(_sku_label(s), s) for s in p["skus"]]
        ans = _answer(f"Tồn kho · {p['name']}", latest, rows, _lead(p))
        return [step4.carry(ans, stock_figures([p]))]
    shown = soonest(products)
    rows = [_row(str(p["name"]), p, str(p["product_id"])) for p in shown]
    lead = (
        f"{len(shown)} sản phẩm sắp hết hàng hoặc cần nhập thêm, sớm nhất là {shown[0]['name']}."
        if shown
        else NONE_RUNNING_OUT_VI
    )
    ans = _answer("Sản phẩm sắp hết hàng / cần nhập thêm", latest, rows, lead)
    return [step4.carry(ans, stock_figures(shown))]


# ------------------------------------------------------------------ freshness


def freshness_answer(latest: date | None) -> list[dict[str, Any]]:
    """The newest complete day held, the same day every screen's footer names
    (`DataPort.shop_daily`, the last `complete` day). None = the neutral "no data" line."""
    if latest is None:
        return [_no_data(NO_FRESHNESS_VI)]
    ans = _answer("Số liệu đến ngày", latest, [], f"Số liệu đến hết {latest:%d/%m}.")
    return [ans]


# ------------------------------------------------------------------ open cards, Kế hoạch month

NO_OPEN_CARDS_VI = "Hiện chưa có thẻ nào chưa làm."
NO_PLAN_MONTH_VI = "Juli chưa có số liệu Kế hoạch của tháng này."
RUNNING = "running"
WITH_DRAFT = "running+draft"


def open_cards_answer(
    cards: list[dict[str, Any]], labels: Any, latest: date
) -> list[dict[str, Any]]:
    """The shop's cards not yet done (`DataPort.open_cards` without the executed ones): the stored
    card's code, its kind's name and its product. Nothing is sent, created or recomputed."""
    todo = [c for c in cards if c.get("status") != "executed"]
    if not todo:
        return [_answer("Thẻ chưa làm", latest, [], NO_OPEN_CARDS_VI)]
    rows = []
    for c in todo[:MAX_CARDS]:
        row: dict[str, Any] = {
            "label_vi": str(c.get("code") or labels.kind(str(c.get("change_kind") or ""))),
            "value_vi": labels.kind(str(c.get("change_kind") or c.get("kind") or "")),
        }
        if c.get("subject_label"):
            row["detail_vi"] = str(c["subject_label"])
        if c.get("item_id"):
            row["item_id"] = str(c["item_id"])
            row["link"] = {"kind": "product", "item_id": str(c["item_id"])}
        rows.append(row)
    more = len(todo) - len(rows)
    lead = f"Có {len(todo)} thẻ chưa làm" + (f", đây là {len(rows)} thẻ đầu." if more > 0 else ".")
    return [_answer("Thẻ chưa làm", latest, rows, lead)]


def plan_month_answer(
    month: dict[str, dict[str, Any]] | None, forecast: bool, latest: date
) -> list[dict[str, Any]]:
    """Kế hoạch's month figures, the screen's own (`DataPort.plan_month`): the month's GMV goal
    (the baseline level plus the cards' uplift) and the GMV so far, "Đang chạy" and "Nếu áp dụng
    nháp". Unknown = "—", never 0; no month figures = the neutral "no data" line."""
    run = (month or {}).get(RUNNING)
    if not run or run.get("goal_gmv") is None:
        return [_no_data(NO_PLAN_MONTH_VI)]
    draft = (month or {}).get(WITH_DRAFT) or {}
    name = "Dự báo GMV tháng" if forecast else "Mục tiêu GMV tháng"
    goal = float(run["goal_gmv"])
    so_far = None if run.get("mtd_gmv") is None else float(run["mtd_gmv"])
    rows = [
        {
            "label_vi": "Đang chạy",
            "value_vi": fmt.value("gmv", goal),
            "detail_vi": f"{name.lower()} {run['month'][-2:]}/{run['month'][:4]}",
        }
    ]
    if draft.get("goal_gmv") is not None:
        rows.append(
            {"label_vi": "Nếu áp dụng nháp", "value_vi": fmt.value("gmv", draft["goal_gmv"])}
        )
    rows.append({"label_vi": f"GMV đến ngày {run['day']}", "value_vi": fmt.value("gmv", so_far)})
    lead = f"{name} {run['month'][-2:]}/{run['month'][:4]}: {fmt.value('gmv', goal)}."
    if so_far is not None and goal > 0:
        pct = fmt.decimal(100 * so_far / goal, 1)
        lead += f" GMV đến hết {latest:%d/%m}: {fmt.value('gmv', so_far)}, đạt {pct} % mục tiêu."
    return [_answer(name, latest, rows, lead)]


# ------------------------------------------------------------------ market price

_POSITION_VI = {"below": "thấp hơn", "above": "cao hơn", "same": "ngang"}


def _per_unit(unit: dict[str, Any] | None, v: float | None) -> str:
    """ "45,000 đ / hộp": the price of ONE unit of the product's pack, "—" when unknown."""
    label = str((unit or {}).get("label") or "")
    return fmt.value("gmv", v) + (f" / {label}" if v is not None and label else "")


def _position(own_pct: float | None) -> str | None:
    if own_pct is None:
        return None
    return "same" if abs(own_pct) < 0.05 else ("above" if own_pct > 0 else "below")


def _position_vi(pos: str, pct: float | None) -> str:
    """ "thấp hơn trung vị 6.7 %": the seller's own price against the market median."""
    if pos == "same" or pct is None:
        return f"{_POSITION_VI[pos]} trung vị"
    return f"{_POSITION_VI[pos]} trung vị {fmt.decimal(abs(pct), 1)} %"


def market_figures(v: dict[str, Any]) -> dict[str, Any]:
    market, own, unit = v.get("market") or {}, v.get("own") or {}, v.get("unit") or {}
    return {
        "frame": "market_price",
        "item_id": v.get("item_id"),
        "name": v.get("name"),
        "median": market.get("median"),
        "average": market.get("average"),
        "n_similar": market.get("n_similar"),
        "unit": unit.get("label"),
        "keyword": v.get("keyword"),
        "collected_on": v.get("collected_on"),
        "stale": bool(v.get("stale")),
        "own_price_per_unit": own.get("price_per_unit"),
        "own_vs_median_pct": market.get("own_vs_median_pct"),
        "own_vs_average_pct": market.get("own_vs_average_pct"),
    }


async def market_answer(
    data: DataPort, item_id: str | None, item_name: str | None, latest: date
) -> list[dict[str, Any]]:
    """The market-price answer of one named product; `available: false` = ONE line (the reader's
    own reason), no number; no reader / no product = the neutral "no data" line."""
    v = await data.market_price(item_id) if item_id else None
    if v is None:
        return [_no_data(NO_MARKET_VI)]
    if not v.get("available") or not v.get("market"):
        return [_no_data(str(v.get("reason_text") or NO_MARKET_VI))]
    market, own, unit = v["market"], v.get("own") or {}, v.get("unit")
    name = str(v.get("name") or item_name or "Sản phẩm")
    when = _day_vi(v.get("collected_on")) if v.get("collected_on") else fmt.NODATA
    stale = f" ({STALE_VI})" if v.get("stale") else ""
    rows: list[dict[str, str | None]] = [
        {
            "label_vi": "Trung vị thị trường",
            "value_vi": _per_unit(unit, market.get("median")),
            "detail_vi": f"{fmt.integer(market['n_similar'])} sản phẩm giống",
        },
        {"label_vi": "Trung bình thị trường", "value_vi": _per_unit(unit, market.get("average"))},
    ]
    if own.get("price_per_unit") is not None:
        pct = market.get("own_vs_median_pct")
        pos = _position(pct)
        rows.append(
            {
                "label_vi": "Giá của bạn",
                "value_vi": _per_unit(unit, own.get("price_per_unit")),
                "detail_vi": None if pos is None else _position_vi(pos, pct),
            }
        )
    keyword = v.get("keyword") or fmt.NODATA
    rows[0]["detail_vi"] = f"{rows[0]['detail_vi']} · từ khoá {keyword} · thu thập {when}{stale}"
    lead = (
        f"{name}: giá thị trường trung vị {_per_unit(unit, market.get('median'))}, trung bình "
        f"{_per_unit(unit, market.get('average'))}, thu thập {when}{stale}."
    )
    shown = [{k: x for k, x in r.items() if x is not None} for r in rows]
    ans = _answer(f"Giá thị trường · {name}", latest, shown, lead)
    return [step4.carry(ans, market_figures(v))]


__all__ = [
    "NO_FRESHNESS_VI",
    "NO_OPEN_CARDS_VI",
    "NO_PLAN_MONTH_VI",
    "NO_MARKET_VI",
    "NO_STOCK_PRODUCT_VI",
    "NO_STOCK_VI",
    "freshness_answer",
    "market_answer",
    "market_figures",
    "open_cards_answer",
    "plan_month_answer",
    "soonest",
    "stock_answer",
    "stock_figures",
]


# ------------------------------------------------------------------ SCA-U2 (C15)


def _keyword_table(cat: dict[str, Any], latest: date) -> dict[str, Any]:
    name = cat.get("l1_cat_name")
    rows = [
        {"label_vi": str(k["keyword"]), "value_vi": fmt.count(k.get("search_cnt"))}
        for k in cat["keywords"]
    ]
    return {
        "type": "data_answer",
        "kind": "metric_list",
        "title_vi": f"{KEYWORDS_TITLE_VI} · {name}" if name else KEYWORDS_TITLE_VI,
        "window_vi": KEYWORDS_READ_ON_VI.format(day=_day_vi(cat.get("read_on"))),
        "fresh_vi": f"Số liệu đến hết {latest:%d/%m}",
        "columns": [KEYWORDS_COLUMN_VI],
        "rows": rows,
    }


async def keywords_answer(
    cats: list[dict[str, Any]], said: str, latest: date
) -> list[dict[str, Any]]:
    """The stored Top Từ Khóa of the latest read, one table per category: the one the question
    names (its name in `said`), else each read category, at most `MAX_CATEGORIES`. No rows =
    the neutral no-figure line, no number."""
    have = [c for c in cats if c.get("keywords")]
    text = fold(said)
    named = [c for c in have if c.get("l1_cat_name") and fold(str(c["l1_cat_name"])) in text]
    shown = (named or have)[:MAX_CATEGORIES]
    if not shown:
        return [_no_data(NO_FIGURE_VI.format(label=KEYWORDS_LABEL_VI))]
    return [_keyword_table(c, latest) for c in shown]
