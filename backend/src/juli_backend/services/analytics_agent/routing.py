"""Intent parse (E1) and Jev routing (E2): thresholds, cross-checks, lookup rules, needs_choice
resume.

The LLM turns the Vietnamese question into English intent JSON (strict tool schema, product phrase
verbatim). One Jev request per intent routes it; code applies the thresholds (J7) and cross-checks
(J6).
A `needs_choice` answer carries `pending`; the seller's tap resumes from it in code, no new Jev
call.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Any

from juli_backend.services.analytics_agent import levers
from juli_backend.services.analytics_agent.chains import CHAIN_METRIC, LEDGER_METRICS
from juli_backend.services.analytics_agent.create_card import CARD_TYPES
from juli_backend.services.analytics_agent.explain import code_in as explain_code_in
from juli_backend.services.analytics_agent.types import (
    DataPort,
    JevPort,
    LabelTable,
    LLMPort,
    Usage,
)
from juli_backend.services.analytics_agent.windows import (
    ASK_PERIODS,
    LAST_N,
    OTHER_PERIOD,
    OTHER_PERIOD_VI,
    PERIOD_VI,
    anchor_for,
    build_windows,
    fold,
    folded,
    has_explicit_range,
    long_days_of,
    named_months_of,
    split_months,
    window_from_phrase,
)
from juli_backend.services.metrics import registry as _registry

MAX_INTENTS = 3  # config value (J3); the rest is offered through `more`
FITS_GO, FITS_NO = 0.7, 0.3
P_TOP, RATIO = 0.6, 2.0
MAX_CLARIFY_TURNS = 2

CHAINS: dict[str, str] = {
    "orders_change": "why the number of orders went down, up, or to zero (not revenue, not click "
    "rates)",
    "ctr_change": "why the click-through rate (clicks / views) changed (not clicks turning into "
    "orders)",
    "ctor_change": "why the conversion from clicks to orders changed (not views or click-through)",
    "gmv_change": "why revenue / GMV / sales value changed (not order count only)",
    "profit_change": "why profit or profit margin changed (not revenue without costs)",
    "ads_change": "why ad spend or ROAS (ad revenue / ad cost) changed (not total revenue)",
    "cost_change": "why marketing cost (ads, affiliate, offers) as a share of net revenue changed",
}
METRICS: dict[str, str] = {
    "gmv": "revenue, GMV, sales value, doanh thu",
    "orders": "number of orders, đơn hàng",
    "aov": "average order value",
    "units": "units / items sold",
    "views": "product views, traffic, lượt xem",
    "clicks": "clicks on products",
    "ctr": "click-through rate, clicks divided by views",
    "ctor": "conversion from clicks to orders, orders divided by clicks",
    "profit": "profit, lợi nhuận, money left after costs",
    "margin": "profit margin, biên lợi nhuận (%)",
    "ads_spend": "advertising spend, chi phí quảng cáo",
    "roas": "ROAS, ad revenue divided by ad spend",
    "cost_ratio": "marketing cost (ads, affiliate, offers) as a share of net revenue",
}
WINDOWS: dict[str, str] = {
    "yesterday_vs_same_weekday": "yesterday or one recent day",
    "this_week_vs_same_days_last_week": "this week so far (Monday to yesterday) compared with the "
    "same days last week",
    "last_7d_vs_prev_7d": "the last 7 days, recently over a few days",
    "last_full_week_vs_week_before": "last calendar week (Mon-Sun) compared with the week before",
    "last_30d_vs_prev_30d": "the last 30 days or 'recently' with no period named",
    "mtd_vs_same_days_last_month": "this month so far compared with last month",
    "last_month_vs_month_before": "the whole of last month compared with the month before it",
    "named_month_vs_previous": "a specific named month compared with the month before it",
}
SCOPES = {"shop": "the whole shop, all products", "product": "one specific product"}
MODES = {
    "why": "asks WHY a number changed, what caused it, or whether something is wrong",
    "lookup": "asks WHAT a number is, HOW MUCH, a top list, or the trend, without asking why",
}
LOOKUPS = {
    "metric_total": "one metric's value for a period, compared with the period before",
    "top_products": "the products ranked by revenue or orders for a period",
    "top_decliners": "the products whose revenue fell the most compared with the period before",
    "daily_trend": "the metric day by day over a period",
    "channel_breakdown": "the metric split by traffic source / channel for a period",
}
CHAIN_ALLOWED_METRICS = {
    "orders_change": {"orders", "units"},
    "gmv_change": {"gmv", "aov"},
    "ctr_change": {"ctr", "clicks", "views"},
    "ctor_change": {"ctor"},
    "profit_change": {"profit", "margin"},
    "ads_change": {"ads_spend", "roas"},
    "cost_change": {"cost_ratio"},
}

# A named metric needs no picker (Q19): the words map to one metric, code decides, not the model.
METRIC_WORDS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (folded(rx), m)
    for rx, m in (
        (r"chi phí quảng cáo|ad(s|vertising)?\s*(spend|cost)|tiền quảng cáo", "ads_spend"),
        (r"roas hoà vốn|roas hòa vốn|break-?even roas", "roas_break_even"),
        (r"roas", "roas"),
        (r"biên gộp|gross margin", "margin_gross"),
        (r"biên đóng góp|contribution margin", "margin_contribution"),
        (r"biên|margin", "margin"),
        (r"ưu đãi|offer cost", "cost_offers"),
        (r"lợi nhuận|profit", "profit"),
        (r"average order value|\baov\b|giá trị đơn trung bình|đơn trung bình", "aov"),
        (r"doanh thu|\bgmv\b|revenue|sales value", "gmv"),
        (r"đơn (bị )?(hủy|huỷ)|hủy đơn|cancell?ed orders?", "cancelled_orders"),
        (r"đơn hàng|số đơn|\borders?\b|(giảm|mất|tụt) (nhiều )?đơn\b", "orders"),
        (r"\bctor\b|chuyển đổi|conversion", "ctor"),
        (r"\bctr\b|click[- ]through", "ctr"),
        (r"lượt xem|\bviews?\b", "views"),
    )
)
DECLINE_WORDS = folded(
    r"biggest (decline|drop|fall)|fell (the )?most|declin|(dropped|fallen|falling) (the )?most|"
    r"giảm (mạnh|nhiều) nhất|giảm mạnh|tụt (mạnh|nhiều)|tụt nhất|worst|"
    r"(giảm|mất|tụt) (số )?đơn( hàng)? (mạnh|nhiều) nhất|mất nhiều đơn( hàng)? nhất"
)
#: a ranking of the orders lost, in the seller's words or the parser's English phrase
_LOST_ORDERS = folded(
    r"(giảm|mất|tụt|rớt) (nhiều |mạnh )?(số )?đơn\b(?! giá)|\bđơn( hàng)? (bị )?(giảm|tụt|mất)\b|"
    r"lost (the most )?orders|orders? (declin|drop|fell|loss)|(declin|drop|fall|loss)\w* "
    r"(in|of) orders"
)


def lost_orders(intent: dict[str, Any]) -> bool:
    """The seller asks which product lost ORDERS (never answered by a GMV ranking)."""
    said = " ".join(str(intent.get(k) or "") for k in ("metric_phrase", "raw_text"))
    return bool(_LOST_ORDERS.search(fold(said)))


#: a top list named in words (the parser's `ranking` slot left none): best sellers, top by a metric
TOP_WORDS = folded(
    r"best[- ]sell|sell(s|ing)? (the )?best|top (\d+ )?(products?|sellers?)|bán (chạy|tốt) nhất|"
    r"bán chạy|sản phẩm (nào )?(tốt|cao) nhất"
)
LIST_LOOKUPS = ("top_products", "top_decliners")
METRIC_CHAIN = {m: c for c, m in CHAIN_METRIC.items()}
METRIC_CHAIN.update(
    roas="ads_change",
    roas_break_even="ads_change",
    ads_spend="ads_change",
    margin="profit_change",
    aov="gmv_change",
)

# An entity the seller names (Q17): the answer must be filtered to it or refused, never a shop
# number under the entity's label.
ENTITY_WORDS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (folded(rx), k)
    for rx, k in (
        # a Shopee programme named as the seller sees it: no reader filters by it -> refusal
        (
            r"chương trình của shop|flash sale của shop|combo khuyến mãi|mua kèm deal sốc|"
            r"mua để nhận quà",
            "program",
        ),
        (r"voucher|mã giảm giá", "voucher"),
        # "phí hoa hồng" / "phí cố định" are Shopee fees, never affiliate commission
        (r"affiliate|tiếp thị liên kết|\bttlk\b|\bkoc\b|\bkol\b|hoa hồng tiếp thị", "affiliate"),
    )
)
_AD_WORDS = folded(r"quảng cáo|\bqc\b|dvht|dịch vụ hiển thị|\bads?\b|advertis")
_CAMPAIGN = folded(r"campaign|chiến dịch")
_PRODUCT_LOSS = folded(
    r"(sản phẩm|products?).{0,40}(lỗ|losing|loss|lose)|(lỗ|losing|loss).{0,40}(sản phẩm|products?)"
)
#: "quảng cáo ... lãi hay lỗ": the ads' own profit, accented words (matched on the casefolded
#: text) so "lại" / "lô" never read as "lãi" / "lỗ"
_ADS_VI = r"(?:quảng cáo|\bqc\b|dvht|dịch vụ hiển thị|\bads?\b)"
_ADS_PROFIT_VI = re.compile(
    rf"{_ADS_VI}[^,.;?!:]{{0,40}}?(?:\blãi\b|\blỗ\b|\bcó lời\b|\blời (?:hay|không)\b|"
    rf"lợi nhuận bao nhiêu)|"
    rf"(?:\blãi (?:hay|hoặc) lỗ|\blỗ (?:hay|hoặc) lãi|lợi nhuận)"
    rf"(?: (?:từ|của|nhờ))? {_ADS_VI}"
)
#: the same without accents (only the unambiguous pairs) and the parser's English phrases
_ADS_PLAIN = r"(?:quang cao|\bqc\b|dvht|dich vu hien thi|\bads?\b|advertising)"
_ADS_PROFIT_PLAIN = re.compile(
    rf"{_ADS_PLAIN}[^,.;?!:]{{0,40}}?(?:\blai (?:hay|hoac) lo\b|\blo (?:hay|hoac) lai\b|"
    rf"\bco (?:lai|loi|lo) (?:khong|ko)\b|\bprofit|\bloss\b|\blos(?:e|es|ing) money)|"
    rf"(?:\blai (?:hay|hoac) lo|\blo (?:hay|hoac) lai|loi nhuan|"
    rf"\bprofit (?:of|from|after|on))(?: (?:tu|cua|nho|the))? {_ADS_PLAIN}"
)
#: "lợi nhuận sau quảng cáo" is the ads' figure unless the words name the shop (then the
#: shop's own profit, which is after ads too)
_PROFIT_AFTER_ADS = re.compile(rf"loi nhuan sau {_ADS_PLAIN}")
_SHOP_WORD = re.compile(r"\bshop\b|cua hang")
_ORGANIC_WORDS = folded(r"organic|tự nhiên")
#: the parser's `metric_key` an ads verdict question may carry (none = not said)
_ADS_VERDICT_METRICS = frozenset(
    {None, "", "none", "profit", "channel_profit_ads", "roas", "cost_ads"}
)
_PROFIT_PHRASE = re.compile(r"\bprofit|\bloss\b|loi nhuan|\blai\b.*\blo\b|\blo\b.*\blai\b")


def _asks_ads_verdict(said: Any) -> bool:
    """These words ask whether the ads made or lost money."""
    text = unicodedata.normalize("NFC", str(said or "")).casefold()
    plain = fold(text)
    return bool(
        _ADS_PROFIT_VI.search(text)
        or _ADS_PROFIT_PLAIN.search(plain)
        or (_PROFIT_AFTER_ADS.search(plain) and not _SHOP_WORD.search(plain))
    )


def ads_total_of(intent: dict[str, Any]) -> bool:
    """The question asks whether the shop's ads as a whole made or lost money: answered from
    the ads' own figures, never the shop's profit. A campaign, one ads line, one product, the
    products losing after ads, a voucher or the affiliate channel keep their own readers. The
    seller's words asking the ads verdict decide it (also in a "why" question), whatever
    metric the parser keyed; the parser's phrases count only with a key that fits an ads
    verdict, its typed slots alone only for a status / compare question."""
    slots = ("entity_phrase", "metric_phrase", "source_phrase", "raw_text")
    blob = fold(" ".join(str(intent.get(k) or "") for k in slots))
    if any(rx.search(blob) for rx in (_CAMPAIGN, _PRODUCT_LOSS, _ORGANIC_WORDS)):
        return False
    if names_product(intent) and not _AD_WORDS.search(
        fold(str(intent.get("product_phrase") or ""))
    ):
        return False
    if ad_line_of(intent) or any(rx.search(blob) for rx, _ in ENTITY_WORDS):
        return False
    if _asks_ads_verdict(intent.get("raw_text")):
        return True
    if intent.get("metric_key") not in _ADS_VERDICT_METRICS:
        return False  # another metric was asked: its own reader (or its refusal)
    if any(_asks_ads_verdict(intent.get(k)) for k in slots):
        return True
    # the parser's typed slots: an ads entity asked for its profit
    return bool(
        intent.get("question_type") in ("status", "compare")
        and _AD_WORDS.search(fold(str(intent.get("entity_phrase") or "")))
        and (
            intent.get("metric_key") in ("profit", "channel_profit_ads")
            or _PROFIT_PHRASE.search(fold(str(intent.get("metric_phrase") or "")))
        )
    )


#: one ads line of Tổng quan's Quảng cáo split (channel_split's ad rows), named beside an ad word
AD_LINE_WORDS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (folded(rx), k)
    for rx, k in (
        (r"dvht\s*shop|dịch vụ hiển thị shop|shop\s*\+|shop plus", "ads_shop"),
        (r"dvht\s*(sản phẩm|sp\b)|dịch vụ hiển thị sản phẩm|product ads", "ads_product"),
        (r"livestream|\blive\b", "ads_livestream"),
        (r"\bkhác\b|\bother\b", "ads_other"),
    )
)
#: affiliate commission named without the channel ("tốn bao nhiêu hoa hồng"); "phí hoa hồng" is
#: a Shopee fee, never the affiliate's
_COMMISSION = folded(r"(?<!phí )hoa hồng|(?<!fee )commission(?! fee)")
_AFFILIATE = folded(r"affiliate|tiếp thị liên kết|\bttlk\b|\bkoc\b|\bkol\b")
#: a Shopee shop programme as sellers write it (full name, short name, English, no accents) ->
#: its capability scope (`metrics.capabilities.SCOPES`); match on `fold(text)`
PROGRAMME_WORDS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (folded(rx), sid)
    for rx, sid in (
        (r"combo khuyến mãi|combo deal|\bcombo\b", "combo"),
        (r"mua kèm|deal sốc|\badd[- ]?on\b", "add_on"),
        (r"flash ?sale", "flash_sale"),
        (r"mua để nhận quà|nhận quà|quà tặng|\bgifts?\b", "gift"),
        (r"chương trình (của )?shop|shop programme|\bprogrammes?\b", "programme"),
    )
)
_NOT_A_PRODUCT = folded(r"^\s*(shop|cửa hàng|cả shop|toàn shop|all products?|tất cả sản phẩm)\s*$")


def programme_of(text: str | None) -> str | None:
    """The shop programme `text` names (its capability scope id), else None."""
    t = fold(text or "")
    return next((sid for rx, sid in PROGRAMME_WORDS if t and rx.search(t)), None)


def names_product(intent: dict[str, Any]) -> bool:
    """The parser's typed `product_phrase` names a product (not the shop, a programme or an
    entity the seller put there)."""
    phrase = str(intent.get("product_phrase") or "").strip()
    if not phrase or _NOT_A_PRODUCT.search(fold(phrase)) or programme_of(phrase):
        return False
    return not any(rx.search(fold(phrase)) for rx, _ in ENTITY_WORDS)


#: registry metric key -> the agent's own metric key (where they differ)
REGISTRY_TO_AGENT = {
    "cost_ads": "ads_spend",
    # Chat's cost chain covers the marketing lines (ads, affiliate, Ưu đãi): the registry's
    # `cost_marketing_pct`. `cost_total_pct` also holds COGS, fees, shipping: not Chat's figure.
    "cost_marketing_pct": "cost_ratio",
    "net_revenue": "net_revenue",
}


def named_metric_of(intent: dict[str, Any]) -> str | None:
    """The metric the seller named: the parser's typed `metric_key` wins; the phrase words are a
    safety net."""
    mk = intent.get("metric_key")
    if mk and mk != "none":
        agent = REGISTRY_TO_AGENT.get(mk, mk)
        if agent in METRICS or agent == "roas_break_even" or agent in LEDGER_METRICS:
            return agent
    return metric_from_phrase(intent.get("metric_phrase"))


def metric_from_phrase(phrase: str | None) -> str | None:
    text = fold(phrase or "")
    for rx, m in METRIC_WORDS:
        if text and rx.search(text):
            return m
    return None


def entity_kind(intent: dict[str, Any]) -> str | None:
    """voucher | affiliate | campaign | program | ads_total (the whole ads' profit) when the
    question names one (not a product: that is `scope`). Scans the seller's own words
    (`raw_text`) as well as the parsed phrases, accented or not. In a message split into several
    intents, the whole message (`msg_text`) is context only: "chiến dịch nào lỗ" beside
    "Quảng cáo tuần trước: ..." is an ad campaign, "tốn bao nhiêu hoa hồng" beside "Tiếp thị
    liên kết" is the affiliate's commission -- the intent's own words still name the entity."""
    # the parser's own entity slot wins; the word lists are only a safety net
    first = fold(str(intent.get("entity_phrase") or ""))
    for rx, k in ENTITY_WORDS:
        if first and rx.search(first):
            return k
    if first and _CAMPAIGN.search(first):
        return "campaign"
    blob = fold(
        " ".join(
            str(intent.get(k) or "")
            for k in ("entity_phrase", "metric_phrase", "source_phrase", "raw_text")
        )
    )
    context = blob + " " + fold(str(intent.get("msg_text") or ""))
    for rx, k in ENTITY_WORDS:
        if rx.search(blob):
            return k
    if ad_line_of(intent):
        return "ad_line"
    if ads_total_of(intent):
        return "ads_total"
    if _CAMPAIGN.search(blob) and _AD_WORDS.search(context):  # a campaign means an ad campaign
        return "campaign"
    if _PRODUCT_LOSS.search(blob) and _AD_WORDS.search(context):  # "sản phẩm nào lỗ sau quảng cáo"
        return "product_loss"
    if _COMMISSION.search(blob) and _AFFILIATE.search(context):
        return "affiliate"
    return None


def voucher_analysis(intent: dict[str, Any]) -> bool:
    """D3: "phân tích voucher 30 ngày" (and paraphrases, accents or not): the shop's vouchers
    analysed over a past window -- answered by code from the tabs' voucher view, never
    "unsupported". A plan / create / advice request is not one (it keeps its own route)."""
    from juli_backend.services.analytics_agent.entities import is_analysis

    if intent.get("question_type") in ("plan", "create_card") or wants_advice(intent):
        return False
    words = " ".join(
        str(intent.get(k) or "") for k in ("metric_phrase", "entity_phrase", "raw_text")
    )
    return entity_kind(intent) == "voucher" and is_analysis(words)


#: B2 (2026-12-08): the stock and market-price questions are answered by code from the readers the
#: screens use (`stock_alert.restock`, `shopee_builder.market_price`): "now" figures, no period
NOW_LOOKUPS = ("stock", "market_price", "freshness", "open_cards", "plan_month")
_STOCK_WORDS = folded(
    r"hết hàng|sắp hết|hết kho|còn (bao nhiêu |mấy )?hàng|tồn kho|cần nhập|nhập thêm|nhập hàng|"
    r"còn bán được|bán ?/ ?ngày|out of stock|in stock|\bstocks?\b|restock|days? (of stock )?left|"
    r"units? (sold )?per day|runs? out|running out"
)
#: a past period, a month, a daily trend: stock is a now-figure, so these keep today's stop
_PAST_WORDS = folded(
    r"hôm qua|tuần (trước|rồi|qua)|tháng (trước|rồi|qua|\d+)|quý|năm (ngoái|trước)|yesterday|"
    r"last (week|month|quarter|year|\d+)|past \d+|\d+ ngày (qua|trước)|theo (từng )?ngày|"
    r"từng ngày|daily|by day|trends?|xu hướng|lịch sử|history"
)
_NOW_WORDS = folded(
    r"hôm nay|today|hiện tại|bây giờ|\bnow\b|current|lúc này|this (week|month)|tuần này|"
    r"tháng này|ngày mai|tomorrow|sắp tới|coming"
)
_MARKET_WORDS = folded(
    r"giá thị trường|so với thị trường|thị trường .{0,20}giá|giá .{0,20}thị trường|"
    r"giá (của )?đối thủ|đối thủ .{0,20}(bán|giá)|giá (các )?shop khác|market (price|median)|"
    r"(price|prices) (vs|versus|against|compared with|compared to) (the )?market|"
    r"competitors?'? price|competitors? (sell|charge)|\bvs\.? market"
)
_KEYWORD_WORDS = folded(r"từ khoá|từ khóa|keywords?")
#: "số liệu đến ngày nào", "dữ liệu cập nhật tới hôm nào", "data mới nhất là ngày mấy"
_FRESHNESS_WORDS = folded(
    r"(số liệu|dữ liệu|data).{0,25}(đến|tới|cập nhật|mới nhất|ngày (nào|mấy)|hôm nào)|"
    r"(cập nhật|mới nhất).{0,25}(số liệu|dữ liệu|data)|data freshness|data (is )?(up to|as of)|"
    r"(latest|newest) (data|day)|how fresh"
)
#: a registry metric that is not a stock figure is never a stock question, whatever its phrase says
_STOCK_IDS = frozenset({"units_per_day", "days_left", "runs_out_on", "restock_units"})
_REGISTRY_IDS = frozenset(_registry.METRICS)


def _said(intent: dict[str, Any]) -> str:
    return fold(
        " ".join(
            str(intent.get(k) or "")
            for k in ("metric_phrase", "entity_phrase", "source_phrase", "raw_text")
        )
    )


def _now_question(intent: dict[str, Any]) -> bool:
    """A question that is not a why / plan / create / advice request and names no other entity."""
    return (
        intent.get("question_type") in ("status", "other")
        and not intent.get("asks_why")
        and not wants_advice(intent)
        and entity_kind(intent) is None
        and ranking_of(intent) == "none"
    )


def stock_question(intent: dict[str, Any]) -> bool:
    """B2: "cần nhập thêm", "bán / ngày", "còn bán được", "hết hàng ngày", "sản phẩm nào sắp hết
    hàng" (accents or not): the stock now, read by code (`lookup="stock"`), never "unsupported".
    A past period or a daily trend of the stock is not one: no history is read, today's stop
    stays."""
    if not _now_question(intent) or named_metric_of(intent) is not None:
        return False
    if intent.get("metric_key") in _REGISTRY_IDS - _STOCK_IDS:  # "flash sale slot units per day"
        return False
    said = _said(intent)
    if not _STOCK_WORDS.search(said) or _KEYWORD_WORDS.search(said):
        return False
    if intent.get("explicit_from") or intent.get("explicit_to") or intent.get("named_month"):
        return False
    when = fold(f"{intent.get('time_phrase') or ''} {intent.get('raw_text') or ''}")
    if _PAST_WORDS.search(when) or _PAST_WORDS.search(said):
        return False
    phrase = fold(str(intent.get("time_phrase") or ""))
    return not phrase.strip() or _NOW_WORDS.search(phrase) is not None


def market_price_question(intent: dict[str, Any]) -> bool:
    """B2: "giá của tôi so với thị trường", "đối thủ bán bao nhiêu" for a NAMED product: the
    product page's market price, read by code (`lookup="market_price"`). Keyword questions are
    not this route."""
    if not _now_question(intent) or not names_product(intent):
        return False
    said = _said(intent)
    return _MARKET_WORDS.search(said) is not None and not _KEYWORD_WORDS.search(said)


def freshness_question(intent: dict[str, Any]) -> bool:
    """ "số liệu đến ngày nào": the newest complete data day (the screens' freshness line), by
    code. A question that names a metric, a period, an entity or a source is that metric's."""
    if not _now_question(intent) or named_metric_of(intent) is not None:
        return False
    if intent.get("metric_key") in _REGISTRY_IDS or intent.get("source_phrase"):
        return False
    if intent.get("explicit_from") or intent.get("named_month"):
        return False
    return _FRESHNESS_WORDS.search(_said(intent)) is not None


#: "thẻ đề xuất nào chưa làm", "đang có thẻ nào": the shop's open cards, from the stored cards
_CARD_WORDS = folded(r"\bthẻ\b|\bcards?\b")
_OPEN_WORDS = folded(
    r"chưa làm|chưa thực hiện|đang mở|đang có|đang chờ|còn (lại )?(nào|bao nhiêu)|"
    r"đề xuất (nào|gì|nào đang)|\bopen\b|pending|not (yet )?(done|executed)"
)
_CARD_ACT_WORDS = folded(r"giải thích|tính (thế|như) nào|tạo|lập|gửi|xoá|xóa|explain|create|delete")
#: Kế hoạch's month: the goal ("mục tiêu") and the forecast ("dự báo") of the whole month
_MONTH_WORDS = folded(r"tháng này|cả tháng|trong tháng|this month|the month|monthly|hàng tháng")
_TARGET_WORDS = folded(r"mục tiêu|target|goal|đạt (được )?(chưa|không)")
_FORECAST_WORDS = folded(r"dự báo|dự phóng|forecast|projection|projected")
_PLAN_METRICS = (None, "none", "gmv")


def open_cards_question(intent: dict[str, Any]) -> bool:
    """The shop's open cards listed ("đang có thẻ đề xuất nào chưa làm"), by code (the stored
    cards, `lookup="open_cards"`). A card to explain, create or delete is not this route."""
    if not _now_question(intent) or named_metric_of(intent) is not None:
        return False
    said = _said(intent)
    return (
        _CARD_WORDS.search(said) is not None
        and _OPEN_WORDS.search(said) is not None
        and _CARD_ACT_WORDS.search(said) is None
        and explain_code_in(said) is None
    )


def plan_month_question(intent: dict[str, Any]) -> bool:
    """Kế hoạch's month figures: "tháng này có đạt mục tiêu GMV không", "dự báo GMV tháng này"
    (`lookup="plan_month"`): the screen's goal and month to date, no second formula."""
    if not _now_question(intent) or intent.get("metric_key") not in _PLAN_METRICS:
        return False
    if intent.get("explicit_from") or intent.get("named_month"):
        return False
    said = _said(intent) + " " + fold(str(intent.get("time_phrase") or ""))
    if not _MONTH_WORDS.search(said) or fold("gmv") not in said:
        return False
    return _TARGET_WORDS.search(said) is not None or _FORECAST_WORDS.search(said) is not None


def forecast_asked(intent: dict[str, Any]) -> bool:
    """The month question asks for the forecast ("dự báo"), not the goal."""
    said = _said(intent)
    return _FORECAST_WORDS.search(said) is not None and _TARGET_WORDS.search(said) is None


def now_route(intent: dict[str, Any]) -> str | None:
    """ "stock" | "market_price" | "freshness" | "open_cards" | "plan_month" | None."""
    if plan_month_question(intent):
        return "plan_month"
    if open_cards_question(intent):
        return "open_cards"
    if stock_question(intent):
        return "stock"
    if freshness_question(intent):
        return "freshness"
    return "market_price" if market_price_question(intent) else None


#: B10 (2026-12-11): "chỉ số hiển thị và chuyển đổi", "traffic": the five traffic metrics of one or
#: more products (or the shop), any period, answered by code (`traffic_table`)
TRAFFIC_METRICS = ("views", "clicks", "ctr", "orders", "ctor")
_TRAFFIC_SET_WORDS = folded(
    r"chỉ số (hiển thị|chuyển đổi|truy cập|lưu lượng)|hiển thị (và|&|,|với) chuyển đổi|"
    r"chuyển đổi (và|&|,|với) hiển thị|\btraffic\b|lượt xem (và|&|,|với) (lượt )?(click|nhấp)|"
    r"views? (and|&) (clicks?|conversions?)|impressions? (and|&) conversions?"
)
_DATA_WORDS = folded(r"\b(dữ liệu|số liệu|chỉ số)\b")
_PRODUCT_WORDS = folded(r"sản phẩm|san pham|products?")
_TRAFFIC_KEYS = (None, "none", *TRAFFIC_METRICS)
_PRODUCT_SPLIT = re.compile(r"\s*(?:,|;|\+|&|\s+(?:và|va)\s+|\s+(?:với|voi)\s+|\s+and\s+)\s*", re.I)


def _other_now_route(intent: dict[str, Any]) -> bool:
    """A stock / market-price question, or a freshness one with no period of its own ("số liệu đến
    ngày nào"); "dữ liệu 90 ngày của A" has a period, so it is a data question, not freshness."""
    route = now_route(intent)
    if route is None:
        return False
    return not (route == "freshness" and long_days_of(str(intent.get("time_phrase") or "")))


def traffic_question(intent: dict[str, Any]) -> bool:
    """B10: the traffic set (Lượt xem, Lượt click, CTR, Đơn hàng, CTOR) of named products or the
    shop. Its own words ("chỉ số hiển thị và chuyển đổi", "traffic") decide; "dữ liệu / số liệu"
    alone counts when it names products and no other metric. A why, advice, entity or ranking
    question is not this route."""
    if (
        intent.get("question_type") not in ("status", "compare", "other")
        or intent.get("asks_why")
        or wants_advice(intent)
        or entity_kind(intent) is not None
        or ranking_of(intent) != "none"
        or intent.get("metric_key") not in _TRAFFIC_KEYS
        or _other_now_route(intent)
    ):
        return False
    said = _said(intent)
    if _TRAFFIC_SET_WORDS.search(said):
        return True
    return (
        intent.get("metric_key") in (None, "none")
        and named_metric_of(intent) is None
        and _DATA_WORDS.search(said) is not None
        and (names_product(intent) or _PRODUCT_WORDS.search(said) is not None)
    )


#: ETL-G4 (D693): the five questions the agent day tables answer, by code (`lookup.run_lookup`
#: kinds, `gold_reads.AGENT_KINDS`). First match wins, in this order; the seller's own words decide
#: (the parser's lookup picker has no such kind).
AGENT_PHRASES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (folded(rx), kind)
    for rx, kind in (
        (
            r"mua kèm(?! deal)|mua cùng|mua chung|hay mua với|cặp sản phẩm|mua đi kèm|"
            r"hay mua gì (cùng|chung)|bought together|frequently bought|"
            r"hay đi (cùng|chung) nhau|đi cùng nhau|thường mua thêm gì|mua thêm gì",
            "product_pairs",
        ),
        (
            r"theo giờ|khung giờ|giờ cao điểm|giờ nào|mấy giờ|by hour|hourly|peak hours?|"
            r"(doanh thu|số lượng bán|số đơn|đơn hàng|(tiền|chi phí) quảng cáo) (mỗi|từng) giờ",
            "sales_by_hour",
        ),
        (
            r"giá (bán )?(mỗi|trên) (đơn vị lẻ|đơn vị|hộp|gói|chai|lon|túi)|"
            r"giá (bán )?(một|1) (hộp|gói|chai|lon|túi)|giá (bán )?trên mỗi (hộp|gói|chai|lon|túi)|"
            r"đơn vị lẻ|số lẻ|giá theo quy cách|quy cách gói|price per (unit|pack)|pack price",
            "pack_prices",
        ),
        (
            r"mức giá trị|khoảng giá trị đơn|giá trị đơn( hàng)? theo (mức|khoảng|nhóm|băng)|"
            r"phân (bổ|bố) giá trị đơn|"
            r"đơn (có )?(từ|trên|hơn) \d+ ?(k|nghìn|ngàn|tr|triệu)\b|"
            r"đơn (có )?(từ )?(2|hai|nhiều) (sản phẩm|sp)|đơn nhiều (sản phẩm|sp)|"
            r"nhiều (sản phẩm|sp) trong (một|1) đơn|order value bands?",
            "order_value_bands",
        ),
        (
            r"giỏ hàng (nào|của khách|mua)|giỏ đơn|theo giỏ|tổ hợp sản phẩm|basket mix|"
            r"market basket|order basket|"
            r"đơn (thường )?(có )?mấy (sản phẩm|sp|món)|"
            r"mỗi đơn (khách )?(mua|có) (bao nhiêu|mấy) (sản phẩm|sp|món)|"
            r"số (sản phẩm|sp) (trên |mỗi |một )+đơn",
            "basket_mix",
        ),
    )
)
#: a cart that is the funnel's add-to-cart, not an order's basket
_NOT_A_BASKET = folded(
    r"thêm vào giỏ|bỏ (vào )?giỏ|add to cart|giỏ hàng bị bỏ|hoà vốn|hòa vốn|break even|"
    r"giỏ hàng tăng|số giỏ hàng"
)
#: an hour phrase inside a Shopee programme's own question ("khung giờ" of a flash sale)
_NOT_AN_HOUR = folded(r"flash ?sale|khung giờ (vàng|flash)")
#: t3 N1: the hour table holds orders, units, GMV and Shopee's ads by hour, nothing else: a ratio,
#: traffic, profit, cancel or stock figure "theo giờ" has no hourly split and keeps its old route
#: (``channel_gmv_ads`` / ``placed_ad_gmv`` are ads GMV; ads orders have no id; no campaign split)
_HOUR_REGISTRY_IDS = frozenset(
    {"orders", "gmv", "units", "cost_ads", "channel_gmv_ads", "placed_ad_gmv"}
)
_NO_HOURLY_SPLIT = folded(
    r"\bctr\b|\bctor\b|chuyển đổi|conversion|lượt xem|\bviews?\b|lượt (click|nhấp)|\bclicks?\b|"
    r"nhấp chuột|\broas\b|\baov\b|giá trị đơn (hàng )?trung bình|đơn trung bình|thêm vào giỏ|"
    r"add to cart|lợi nhuận|\bprofit\b|biên (lợi nhuận|gộp|đóng góp)|margin|tồn kho|\bstock\b|"
    r"đơn (bị )?(hủy|huỷ)|hủy đơn|hoàn (đơn|hàng|tiền)|refund|lượt truy cập|traffic|\bcpa\b|"
    r"\broi\b|người xem|số khách|lượng khách|(số|lượng) người mua|người mua mới|\bbuyers?\b|"
    r"\bviewers?\b|\bvisitors?\b|"
    r"khách (mới|truy cập)"
)
#: the hour table is paid, not cancelled, not refunded: a seller who says so asks its own question
_EXCLUDES_CANCELLED = folded(
    r"(không (tính|gồm|kể|bao gồm)|chưa (tính|gồm|kể)|trừ( đi)?|bỏ|loại( trừ| bỏ)?|ngoại trừ|"
    r"không|sau|đã trừ|without|excluding|minus)"
    r" (các |những )?(đơn )?(bị )?((hủy|huỷ|hoàn)( đơn| hàng| tiền)?|refunds?)"
    r"|(đơn )?(bị )?(hủy|huỷ|hoàn)( đơn| hàng| tiền)? (không|chưa) (tính|gồm|kể)"
)
#: t3 N1: a traffic-source channel (the hour table's channel is only the affiliate flag)
_HOUR_CHANNEL = folded(r"livestream|\blive\b|video|thẻ sản phẩm|product card|organic|trang shop")


def _hour_split_missing(intent: dict[str, Any], said: str) -> bool:
    """The seller asks the hours of a metric the hour table does not split, or of a channel it
    does not hold (the answer would be all-channel orders by hour under another name)."""
    key = intent.get("metric_key")
    if key and key != "none" and key not in _HOUR_REGISTRY_IDS:
        return True
    kept = _EXCLUDES_CANCELLED.sub(" ", said)
    return bool(_NO_HOURLY_SPLIT.search(kept) or _HOUR_CHANNEL.search(said))


def agent_question(intent: dict[str, Any]) -> str | None:
    """The ETL-G4 lookup kind the seller asks for (basket mix, order value bands, product pairs,
    sales by hour, pack prices), else None. A why, advice, entity (voucher, affiliate, a Shopee
    programme) or stock / market-price question is not this route."""
    if (
        intent.get("question_type") not in ("status", "compare", "other")
        or intent.get("asks_why")
        or wants_advice(intent)
        or entity_kind(intent) is not None
        or now_route(intent) is not None
    ):
        return None
    said = _said(intent)
    for rx, kind in AGENT_PHRASES:
        if rx.search(said):
            if kind == "basket_mix" and _NOT_A_BASKET.search(said):
                return None
            if kind == "sales_by_hour" and (
                _NOT_AN_HOUR.search(said) or _hour_split_missing(intent, said)
            ):
                return None
            return kind
    return None


def product_phrases(intent: dict[str, Any]) -> list[str]:
    """The product names the seller wrote in one slot ("A và B", "A, B"), one phrase each."""
    phrase = str(intent.get("product_phrase") or "").strip()
    if not phrase or not names_product(intent):
        return []
    return [p for p in _PRODUCT_SPLIT.split(phrase) if p.strip()]


def traffic_window(intent: dict[str, Any]) -> tuple[str | None, int | None]:
    """(window, n_days) of a traffic question: any "N ngày" / "N tháng" is the rolling `LAST_N`
    window, dates are "custom" (the engine reads them), else the period the seller named."""
    if intent.get("explicit_from") and intent.get("explicit_to"):
        return "custom", None
    said = str(intent.get("time_phrase") or "")
    if has_explicit_range(said) or has_explicit_range(str(intent.get("raw_text") or "")):
        return "custom", None
    if n := long_days_of(said):
        return LAST_N, n
    if named := named_period(intent):
        return named, None
    raw = str(intent.get("raw_text") or "")
    if n := long_days_of(raw):
        return LAST_N, n
    return window_from_phrase(raw), None


def ad_line_of(intent: dict[str, Any]) -> str | None:
    """ads_product | ads_shop | ads_livestream | ads_other when the intent's own words name one
    ads line together with an ad word ("Quảng cáo Livestream", "DVHT Shop+")."""
    blob = fold(
        " ".join(
            str(intent.get(k) or "")
            for k in ("entity_phrase", "metric_phrase", "source_phrase", "raw_text")
        )
    )
    if not _AD_WORDS.search(blob):
        return None
    return next((k for rx, k in AD_LINE_WORDS if rx.search(blob)), None)


def ranking_of(intent: dict[str, Any]) -> str:
    """top | decline | none: the parser's typed slot, else the intent's own words (a best-seller
    or biggest-drop list is answered as one, never by asking which number)."""
    typed = str(intent.get("ranking") or "none")
    if typed in ("top", "decline"):
        return typed
    said = fold(str(intent.get("metric_phrase") or ""))
    if DECLINE_WORDS.search(said):
        return "decline"
    if TOP_WORDS.search(said):
        return "top"
    return "none"


def window_of(intent: dict[str, Any]) -> str | None:
    """The window the seller named (owner #113: never asked, never moved), else None: the
    question names no period and Chat asks for one (`ASK_PERIODS`). Explicit dates run as given
    (`custom`, the engine reads them)."""
    return named_period(intent)


def _ask_period(dec: dict[str, Any]) -> dict[str, Any]:
    """Owner #113: no period named -> one question, the period buttons; nothing is assumed."""
    dec.update(outcome="needs_choice", remaining=[("window", list(ASK_PERIODS))])
    return dec


def named_period(intent: dict[str, Any]) -> str | None:
    """The window the seller named in words or dates ("custom" for explicit dates), else None."""
    if intent.get("explicit_from") and intent.get("explicit_to"):
        return "custom"
    if intent.get("named_month"):
        return "named_month_vs_previous"
    return window_from_phrase(intent.get("time_phrase"))


#: the empty value of each create-card slot (the strict schema allows no optional / union fields)
CARD_SLOT_EMPTY: dict[str, Any] = {
    "card_type": "none",
    "from_date": "",
    "to_date": "",
    "start_hour": -1,
    "amount": -1,
    "amount_unit": "none",
    "min_spend": -1,
    "quantity": -1,
    "name": "",
    "daily_budget": -1,
    "roas_target": -1,
}
CREATE_SLOTS = (
    "card_type",
    "from_date",
    "to_date",
    "start_hour",
    "amount",
    "amount_unit",
    "min_spend",
    "quantity",
    "name",
    "daily_budget",
    "roas_target",
)


def _registry_metric_keys() -> list[str]:
    from juli_backend.services.metrics.registry import METRICS as REG

    return list(REG)


def _registry_metric_names() -> str:
    """User-facing metric names, generated from registry.py (never hand-typed)."""
    from juli_backend.services.metrics.registry import METRICS

    return "; ".join(f"{k} = {m.label_vi}" for k, m in METRICS.items() if "{" not in m.label_vi)


INTENT_TOOL: dict[str, Any] = {
    "name": "emit_intent",
    "strict": True,
    "description": "Return the seller's question as structured English intent.",
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["intents", "restated_vi"],
        "properties": {
            "restated_vi": {
                "type": "string",
                "description": "the seller's question restated as one full Vietnamese sentence "
                "(never a placeholder)",
            },
            "intents": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "question_type",
                        "metric_phrase",
                        "claimed_direction",
                        "time_phrase",
                        "explicit_from",
                        "explicit_to",
                        "named_month",
                        "product_phrase",
                        "source_phrase",
                        "entity_phrase",
                        "metric_key",
                        "ranking",
                        "asks_why",
                        "needs_advice",
                        "goal",
                        "card",
                        "card_kind",
                    ],
                    "properties": {
                        "question_type": {
                            "type": "string",
                            "enum": [
                                "why_changed",
                                "status",
                                "compare",
                                "plan",
                                "create_card",
                                "explain_card",
                                "other",
                            ],
                        },
                        "metric_phrase": {"type": ["string", "null"]},
                        "claimed_direction": {
                            "type": "string",
                            "enum": ["down", "up", "zero", "changed", "none"],
                        },
                        "time_phrase": {"type": ["string", "null"]},
                        "explicit_from": {
                            "type": ["string", "null"],
                            "description": "YYYY-MM-DD only if the seller gave dates",
                        },
                        "explicit_to": {"type": ["string", "null"]},
                        "named_month": {
                            "type": ["string", "null"],
                            "description": 'YYYY-MM if one month is named; "YYYY-MM,YYYY-MM" '
                            "(oldest first) when two months are compared",
                        },
                        "product_phrase": {
                            "type": ["string", "null"],
                            "description": "the product words copied exactly as the seller wrote "
                            "them, no translation",
                        },
                        "source_phrase": {"type": ["string", "null"]},
                        "metric_key": {
                            "type": "string",
                            "enum": [*_registry_metric_keys(), "none"],
                            "description": "the registry key of the metric the seller asks about "
                            "(the prompt lists key = label); none when no metric is asked",
                        },
                        "ranking": {
                            "type": "string",
                            "enum": ["none", "top", "decline"],
                            "description": "top = best sellers / top by a metric; decline = the "
                            "biggest drop; none = not a ranking",
                        },
                        "asks_why": {
                            "type": "boolean",
                            "description": "true when the seller also asks why",
                        },
                        "needs_advice": {
                            "type": "boolean",
                            "description": "true when the seller asks what to do, what to "
                            "prioritise, what to do first or which card to open, or asks "
                            "whether to do something (raise the ads budget, stop a campaign "
                            "or a product's ads), what to fix (a title, a price, a cover "
                            "image, a description) or how to handle or what to do about a problem "
                            "in the shop's own data, over the "
                            "shop's own data (a plan, a priority, a recommendation)",
                        },
                        "goal": {
                            "type": "string",
                            "enum": [
                                "none",
                                "plan_week",
                                "prioritise",
                                "ads",
                                "profit",
                                "traffic",
                                "pricing_promo",
                                "product",
                            ],
                            "description": "what the advice is for; none when needs_advice is "
                            "false",
                        },
                        "card_kind": {
                            "type": "string",
                            "enum": [*levers.card_kinds(None), "none"],
                            "description": "the card / change kind the seller asks about (can a "
                            "new title raise AOV, will a combo lift CTR); none when no kind is "
                            "named",
                        },
                        "card": {
                            "type": "object",
                            "description": "only for question_type create_card; otherwise leave "
                            "every field at its empty value",
                            "additionalProperties": False,
                            "required": list(CARD_SLOT_EMPTY),
                            "properties": {
                                "card_type": {
                                    "type": "string",
                                    "enum": [*CARD_TYPES, "none"],
                                    "description": "the kind of card; none when not said",
                                },
                                "from_date": {
                                    "type": "string",
                                    "description": "YYYY-MM-DD or empty",
                                },
                                "to_date": {"type": "string", "description": "YYYY-MM-DD or empty"},
                                "start_hour": {
                                    "type": "integer",
                                    "description": "flash sale start hour 0-23, -1 if unsaid",
                                },
                                "amount": {
                                    "type": "number",
                                    "description": "discount value said, -1 if unsaid",
                                },
                                "amount_unit": {"type": "string", "enum": ["vnd", "pct", "none"]},
                                "min_spend": {
                                    "type": "integer",
                                    "description": "minimum order in đ, 0 = none, -1 when not said",
                                },
                                "quantity": {"type": "integer", "description": "-1 when not said"},
                                "name": {"type": "string", "description": "a name given, or empty"},
                                "daily_budget": {
                                    "type": "integer",
                                    "description": "ads_new: the daily ads budget in đ, -1 when "
                                    "not said",
                                },
                                "roas_target": {
                                    "type": "number",
                                    "description": "ads_new: a ROAS target the seller names, -1 "
                                    "when not said (never inferred)",
                                },
                            },
                        },
                        "entity_phrase": {
                            "type": ["string", "null"],
                            "description": "a voucher, affiliate / commission, ad campaign or "
                            "shop programme (combo, add-on deal / mua kèm, flash sale, gift / mua "
                            "để nhận quà, chương trình của shop) the seller names, copied as "
                            "written; null when none",
                        },
                    },
                },
            },
        },
    },
}


PARSE_SYSTEM = (
    "Turn a Shopee seller's Vietnamese question into English intent JSON by calling emit_intent. "
    "Today is {today} (Vietnam). Split a message that asks about several metrics into one intent "
    "each. "
    "Write phrases in plain English, except product_phrase: copy the seller's own product words "
    "verbatim. "
    "The seller's metrics are named in this registry (a question that asks for or about any of "
    "them is 'status' or 'why_changed', never 'other'; set metric_key to its key, none if no "
    "metric is asked; ranking is top for best sellers / top by a metric, decline for the biggest "
    "drop; asks_why is true when the seller also asks why): " + _registry_metric_names() + ". "
    "Do not invent ids. Dates only when the seller states them. Questions not about the shop's own "
    "sales/traffic data (competitors, tax, forecasts) get question_type 'other'. A question asking "
    "what the shop should do next week is question_type 'plan' (only that, not how-to "
    "questions). A question that asks what to do, what to prioritise, what to do first or which "
    "card to open, or asks whether to do something (raise the ads budget, turn off campaigns, stop "
    "a product's ads) or what to fix, how to handle or what to do about a problem in the shop's "
    "own data (expired deal prices, titles, prices, cover image, description, unspent ads "
    "budget), about the shop's own numbers (not a general how-to or knowledge question about "
    "how Shopee works, not an order to create or change something), sets needs_advice true and a "
    "goal; "
    "how to raise or improve one of the shop's own numbers (làm sao tăng CTR cho shop, tăng đơn "
    "của shop) and how the shop should run a promotion or voucher (cuối tuần nên chạy voucher "
    "thế nào) are advice over the shop's own data too: needs_advice true with its goal "
    "(traffic, pricing_promo, ...), never 'other'; "
    "every other question has needs_advice false and goal none. A question about ONE "
    "product's profit, margin, revenue or orders is question_type 'status' with product_phrase, "
    "never 'other'. "
    "A question that asks both what and why (for example the products that fell most, and "
    "why) is ONE intent with ranking and asks_why true. "
    "A request to create or change something (voucher, discount, combo, deal, gift, "
    "flash sale, price, product name / title, cover, variation set, a new product ads campaign "
    "= Dịch vụ hiển thị Sản phẩm / quảng cáo sản phẩm mới, card_type ads_new with daily_budget "
    "and a roas_target only when named) is question_type "
    "'create_card': fill the `card` object with only the slots the seller said (dates as "
    "YYYY-MM-DD in the year of today, amount with amount_unit vnd or pct, 100k = 100000) and "
    "leave every other field at its empty value (none, empty text, -1); never invent a value. "
    "A request to explain a card ('giải thích thẻ này', a pasted card code like JC-2611-0196, "
    "'thẻ này tính thế nào') is question_type 'explain_card', every other slot at its empty "
    "value. "
    "card_kind is the change kind the seller names when asking what it moves (can a new title "
    "raise AOV) or asking for one by a goal; none otherwise. "
    "An order to change the ads budget, a ROAS target or an "
    "affiliate commission (not a question whether to), a how-to or knowledge question about "
    "Shopee itself, not the shop's own numbers (how to get views for a new product, how a Shopee "
    "fee is calculated) and a question about competitors are question_type 'other'."
)
RESTATE_PREFIX = "Đang tìm hiểu: "
_PREFIXES = re.compile(r"^\s*(đang tìm hiểu|tôi hiểu)\s*[:：]\s*", re.I)
_PLACEHOLDER = re.compile(r"(placeholder|lorem|^\W*$|^(n/?a|none|null|tbd|\.\.\.|…)$)", re.I)


def clean_restatement(restated: str | None, seller_text: str) -> str:
    """Restatement guard: empty / placeholder / no letters -> the seller's own words. Always
    prefixed."""
    body = _PREFIXES.sub("", restated or "").strip()
    if not body or _PLACEHOLDER.search(body) or not re.search(r"[^\W\d_]{2,}", body):
        body = seller_text.strip()
    return RESTATE_PREFIX + body.rstrip(".")


def flatten_card(intent: dict[str, Any]) -> dict[str, Any]:
    """The schema's `card` object (sentinels for "not said") becomes the flat slots the engine
    reads, None for "not said". An intent with the flat slots already (tests, old rows) is kept."""
    card = intent.pop("card", None)
    if not isinstance(card, dict):
        return intent
    for k, empty in CARD_SLOT_EMPTY.items():
        v = card.get(k, empty)
        intent[k] = None if v == empty else v
    return intent


#: a card pasted as the seller's app shows it ("P1 · 8k / 179k Lợi nhuận đóng góp dự kiến (3 ngày):
#: +8k hiện tại: 179k GMV dự kiến: +250k"): its own field names
_PASTED_CARD = folded(r"(đóng góp|lợi nhuận|gmv|đơn) dự kiến.{0,40}hiện tại|hiện tại.{0,40}dự kiến")


def card_explain_asked(intent: dict[str, Any], text: str) -> bool:
    """A card code (JC-2610-0001) in the message, or a pasted card, when the parser typed the ask
    "other" / "status": the seller wants that card's inputs and arithmetic, so it is an
    `explain_card` (explain.py reads the STORED card; nothing is recomputed)."""
    if intent.get("question_type") not in ("other", "status"):
        return False
    if explain_code_in(text) is not None:
        return True
    return intent.get("question_type") == "other" and _PASTED_CARD.search(fold(text)) is not None


async def parse_intents(
    llm: LLMPort, text: str, today: date
) -> tuple[dict[str, Any] | None, Usage]:
    """Strict-schema parse, one retry. Returns {"restated", "intents", "more"} or None (-> template
    buttons)."""
    cost = 0.0
    for _ in range(2):
        out, u = await llm.parse(PARSE_SYSTEM.format(today=today.isoformat()), INTENT_TOOL, text)
        cost += u.cost_usd
        intents = (out or {}).get("intents")
        if isinstance(intents, list) and intents and all(isinstance(i, dict) for i in intents):
            for i in intents:
                flatten_card(i)
            if len(intents) == 1 and card_explain_asked(intents[0], text):
                intents[0]["question_type"] = "explain_card"
            return (
                {
                    "restated": clean_restatement((out or {}).get("restated_vi"), text),
                    "intents": intents[:MAX_INTENTS],
                    "more": intents[MAX_INTENTS:],
                },
                Usage(cost_usd=cost),
            )
    return None, Usage(cost_usd=cost)


#: a chain of asks: "A và B và C", "A, B; C" (folded text)
_ASK_SPLIT = re.compile(r"\s+(?:va|and)\s+|\s*[,;]\s*", re.I)
_SLOTS = ("product_phrase", "entity_phrase", "source_phrase")


#: "chiến dịch nào đang lỗ" / "sản phẩm nào lãi": the scope's profit, one ask of the list
_LOSS_OR_GAIN = re.compile(r"\bnao\b.*\b(lo|lai)\b|\b(lo|lai)\b.*\bnao\b")
#: at most this many asks from one "<scope / time>: A, B, C" list
SCOPE_LIST_CAP = 3


def _scope_list(folded: str) -> tuple[list[str], list[str]] | None:
    """``"quang cao tuan nay so voi tuan truoc: chi phi, roas, chien dich nao dang lo"``: a shared
    scope / time before the colon and a list of metrics after it. Each item is read alone, else
    with the head's words ("chi phi" + "quang cao ..." = ads spend); "nào lỗ / lãi" is the scope's
    profit. None unless there are two or more items and every item names a metric."""
    head, sep, tail = folded.partition(":")
    if not sep or not head.strip():
        return None
    items = [x.strip() for x in _ASK_SPLIT.split(tail) if x.strip()][:SCOPE_LIST_CAP]
    if len(items) < 2:
        return None
    metrics: list[str] = []
    for item in items:
        m = metric_from_phrase(item) or metric_from_phrase(f"{item} {head.strip()}")
        if m is None and _LOSS_OR_GAIN.search(item):
            m = "profit"
        if m is None:
            return None
        metrics.append(m)
    return (items, metrics) if len(set(metrics)) >= 2 else None


def split_asks(intent: dict[str, Any], text: str) -> list[dict[str, Any]] | None:
    """The parser merged a chain of asks into one intent (paid sample 29/11: "gmv ... và đơn
    hàng ... và aov ..." answered GMV only): when the seller's message splits on "và" / "," /
    ";" into two or more parts that each name their own metric, one intent per part, in order
    (the caller keeps the intent cap; the rest are offered). A part's typed slot (product,
    entity, source) stays where its words are, or on every part when no part has them. None
    when the message is one ask ("doanh thu tuần này và tuần trước")."""
    if intent.get("question_type") not in ("status", "why_changed", "compare"):
        return None
    if wants_advice(intent) or ranking_of(intent) != "none":
        return None
    folded = fold(text or "").strip(" ?.!")
    listed = _scope_list(folded)
    if listed is not None:
        parts, metrics = listed
    else:
        parts = [x for x in _ASK_SPLIT.split(folded) if x.strip()]
        if len(parts) < 2:
            return None
        found = [metric_from_phrase(x) for x in parts]
        metrics = [m for m in found if m is not None]
        if len(metrics) < len(parts) or len(set(metrics)) < 2:
            return None
    agent_to_registry = {a: r for r, a in REGISTRY_TO_AGENT.items()}
    out: list[dict[str, Any]] = []
    for part, m in zip(parts, metrics, strict=True):
        it = {**intent, "metric_phrase": part, "metric_key": agent_to_registry.get(m, m)}
        it.pop("raw_text", None)
        for slot in _SLOTS:
            said = fold(str(intent.get(slot) or "")).strip()
            if said and any(said in x for x in parts) and said not in part:
                it[slot] = None
        out.append(it)
    return out


# ------------------------------------------------------------------ Jev request


def _crit(d: dict[str, str]) -> dict[str, str]:
    return dict(d)


async def route(jev: JevPort, intent: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], Usage]:
    """The Jev routing answers of one intent; a plan / create request needs none (code decides)."""
    if (
        intent.get("question_type") in ("plan", "create_card", "explain_card")
        or wants_advice(intent)
        or voucher_analysis(intent)
        or now_route(intent) is not None
    ):
        return {}, Usage()
    return await jev.ask(jev_state(intent), routing_questions(intent))


async def classify(text: str, today: date, llm: LLMPort, jev: JevPort) -> dict[str, Any]:
    """Parse + routing decision of one message, with NO data reads: what Juli understood and which
    route it would take. For the 20-question check; costs one parse and one Jev call per intent."""
    parsed, usage = await parse_intents(llm, text, today)
    if parsed is None:
        return {"outcome": "parse_failed", "intents": []}
    single = len(parsed["intents"]) == 1
    out: list[dict[str, Any]] = []
    for intent in parsed["intents"]:
        if single:
            intent["raw_text"] = text
        else:
            intent["msg_text"] = text
        answers, _ = await route(jev, intent)
        dec = (
            decide(intent, answers)
            if answers
            or wants_advice(intent)
            or voucher_analysis(intent)
            or now_route(intent) is not None
            or intent.get("question_type") in ("create_card", "explain_card")
            else {"outcome": "go", "checks": {}}
        )
        out.append(
            {
                "intent": {k: v for k, v in intent.items() if k not in ("raw_text", "msg_text")},
                "outcome": dec.get("outcome"),
                "mode": dec.get("mode"),
                "goal": dec.get("goal"),
                "chain": dec.get("chain"),
                "metric": dec.get("metric"),
                "window": dec.get("window"),
                "lookup": dec.get("lookup"),
                "entity": entity_kind(intent),
                "card_type": intent.get("card_type"),
                "checks": dec.get("checks"),
            }
        )
    return {
        "restated": parsed["restated"],
        "outcome": "parsed",
        "intents": out,
        "cost_usd": usage.cost_usd,
    }


def jev_state(intent: dict[str, Any]) -> dict[str, Any]:
    keys = [
        "question_type",
        "metric_phrase",
        "claimed_direction",
        "time_phrase",
        "product_phrase",
        "source_phrase",
    ]
    return {"intent": {k: intent.get(k) for k in keys}}


def routing_questions(intent: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """One routing request per intent; fixed option order (J6f); window dropped when dates are
    explicit."""
    qs: dict[str, dict[str, Any]] = {
        "fits": {
            "type": "noul",
            "instructions": (
                "Does `intent` ask why one of the shop's own sales or traffic numbers (orders, "
                "revenue/GMV, average "
                "order value, views, clicks, click-through rate, conversion, profit, profit "
                "margin, ad spend, ROAS, "
                "costs) changed, how much it is, a top list or its trend?"
            ),
        },
        "mode": {
            "type": "choice",
            "instructions": "Is `intent` asking why something changed, or only asking "
            "for a value / list / trend?",
            "criteria": _crit(MODES),
        },
        "lookup": {
            "type": "choice",
            "instructions": "If `intent` only asks for data, which kind of data?",
            "criteria": _crit(LOOKUPS),
        },
        "chain": {
            "type": "choice",
            "instructions": "Which analysis fits `intent`?",
            "criteria": _crit(CHAINS),
        },
        "metric": {
            "type": "choice",
            "instructions": "Which metric does `intent` ask about?",
            "criteria": _crit(METRICS),
        },
        "scope": {
            "type": "choice",
            "instructions": "Does `intent` ask about the whole shop or one specific product?",
            "criteria": _crit(SCOPES),
        },
        "product_named": {"type": "noul", "instructions": "Does `intent` name a specific product?"},
        "metric_named": {
            "type": "noul",
            "instructions": "Does `intent` name one specific number to look at "
            "(orders, revenue, GMV, average order value, views, clicks, CTR, CTOR, conversion, "
            "profit, "
            "margin, ad spend, ROAS, costs), rather than the shop in general?",
        },
    }
    if not (intent.get("explicit_from") and intent.get("explicit_to")):
        qs["window"] = {
            "type": "choice",
            "instructions": "Which time comparison does `intent` ask for?",
            "criteria": _crit(WINDOWS),
        }
    return qs


def choice_ok(a: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    probs = sorted((a.get("probabilities") or {}).items(), key=lambda kv: -kv[1])
    top = probs[0] if probs else (a.get("choice"), 1.0)
    second = probs[1][1] if len(probs) > 1 else 0.0
    ratio = top[1] / second if second else float("inf")
    ok = top[1] >= P_TOP and ratio >= RATIO
    return ok, {
        "pick": top[0],
        "p_top": round(top[1], 4),
        "p_second": round(second, 4),
        "ratio": None if ratio == float("inf") else round(ratio, 2),
        "rule": f"p_top>={P_TOP} and ratio>={RATIO}",
        "pass": ok,
        "top2": [p[0] for p in probs[:2]],
    }


#: "phân tích tuần vừa rồi": the shop analysed as a whole (accents or not); "đánh giá" /
#: "hiệu quả" also name a voucher's or a product's own figures, so they are not here
_ANALYSE_SHOP = folded(r"phân tích|\banaly[sz]|tổng hợp|tổng kết")


def analysis_only(intent: dict[str, Any]) -> bool:
    """An analysis request that names no metric, product, ranking, entity or card (paid sample
    29/11: "Phân tích tuần vừa rồi" asked "which number?"): the weekly analysis, as a plan."""
    if intent.get("question_type") in ("plan", "create_card", "explain_card"):
        return False
    said = " ".join(str(intent.get(k) or "") for k in ("raw_text", "metric_phrase"))
    if not _ANALYSE_SHOP.search(fold(said)):
        return False
    if named_metric_of(intent) or names_product(intent) or ranking_of(intent) != "none":
        return False
    if intent.get("card_kind") not in (None, "", "none"):
        return False
    return entity_kind(intent) is None and not programme_of(said)


def wants_advice(intent: dict[str, Any]) -> bool:
    """The parser's typed slots decide: a plan, or needs_advice, over the shop's own data; an
    analysis word with nothing else named is the weekly analysis (`analysis_only`). A create
    request is never advice."""
    if intent.get("question_type") == "create_card":
        return False
    if intent.get("question_type") == "plan" or intent.get("needs_advice") is True:
        return True
    return analysis_only(intent)


def _mode_of(intent: dict[str, Any]) -> str:
    """The mode the parser's slots imply when the router is split: why only for a why question."""
    if intent.get("question_type") == "why_changed" or intent.get("asks_why"):
        return "why"
    return "lookup" if intent.get("question_type") in ("status", "compare") else "why"


def decide(intent: dict[str, Any], answers: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Thresholds (J7) + cross-checks (J6b) + lookup rules. `outcome` = go | needs_choice |
    unsupported."""
    dec: dict[str, Any] = {"checks": {}}
    if intent.get("question_type") == "create_card":  # J10: a card from a free request
        dec.update(outcome="go", mode="create")
        return dec
    if intent.get("question_type") == "explain_card":  # T4: one stored card, no recompute
        dec.update(outcome="go", mode="explain")
        return dec
    if wants_advice(intent):  # a plan / priority / "what first" request: the LLM advises (J1)
        dec.update(
            outcome="go",
            mode="advise",
            window=window_from_phrase("last week"),
            goal=str(intent.get("goal") or "none"),
        )
        return dec
    if voucher_analysis(intent):  # D3: the voucher view answers it, by code (no router)
        dec.update(outcome="go", mode="lookup", lookup="metric_total", metric=None)
        dec["window"] = window_of(intent)
        return dec if dec["window"] else _ask_period(dec)
    if traffic_question(intent):  # B10: the traffic set of products, any period, by code
        window, n_days = traffic_window(intent)
        dec.update(outcome="go", mode="lookup", lookup="traffic_table", metric=None, window=window)
        dec["scope"] = "product" if product_phrases(intent) else "shop"
        if n_days:
            dec["n_days"] = n_days
        return dec if window else _ask_period(dec)
    if (agent := agent_question(intent)) is not None:  # ETL-G4: the agent day tables, by code
        window, n_days = traffic_window(intent)
        if window == "custom" and not (intent.get("explicit_from") and intent.get("explicit_to")):
            window = None  # a typed range the engine cannot read: asked, never guessed
        dec.update(outcome="go", mode="lookup", lookup=agent, metric=None, window=window)
        dec["scope"] = "product" if agent != "basket_mix" and names_product(intent) else "shop"
        if n_days:
            dec["n_days"] = n_days
        return dec if window else _ask_period(dec)
    if (now := now_route(intent)) is not None:  # B2: stock / market price, by code (no router)
        dec.update(outcome="go", mode="lookup", lookup=now, metric=None, window=None)
        dec["scope"] = "product" if names_product(intent) else "shop"
        return dec
    fits = answers["fits"]["noul"]
    dec["checks"]["fits"] = {
        "noul": round(fits, 4),
        "rule": f">={FITS_GO} go, <={FITS_NO} unsupported",
    }
    if intent.get("question_type") == "other" and fits < FITS_GO:
        dec["outcome"] = "unsupported"
        return dec
    if fits <= FITS_NO:
        dec["outcome"] = "unsupported"
        return dec
    if preset0 := window_of(intent):  # the seller's period is kept, whatever the picker asks next
        dec["window"] = preset0
        dec["checks"]["window"] = {"pick": preset0, "rule": "phrase"}
    rank = ranking_of(intent)
    if rank in ("top", "decline"):  # the typed slot (or the intent's own words) decides, no picker
        dec.update(
            outcome="go",
            mode="lookup",
            lookup="top_decliners" if rank == "decline" else "top_products",
        )
        dec["window"] = window_of(intent)
        dec["metric"] = named_metric_of(intent) or "gmv"
        if rank == "decline" and lost_orders(intent):
            dec["metric"] = "orders"
        return dec if dec["window"] else _ask_period(dec)
    ranking = False  # a ranking question needs no metric: it defaults to GMV decline
    if "mode" in answers and "lookup" in answers:
        okm, im = choice_ok(answers["mode"])
        okl, il = choice_ok(answers["lookup"])
        ranking = okm and okl and im["pick"] == "lookup" and il["pick"] in LIST_LOOKUPS
    ent = entity_kind(intent)
    if ent and fits > FITS_NO:  # an entity is answered from its own rows by code (Q17): no picker
        dec.update(outcome="go", mode="lookup", lookup="metric_total")
        dec["window"] = window_of(intent)
        named = named_metric_of(intent)
        dec["metric"] = named or (
            choice_ok(answers["metric"])[1]["pick"] if "metric" in answers else None
        )
        return dec if dec["window"] else _ask_period(dec)
    named_metric = named_metric_of(intent)
    if (
        fits < FITS_GO and not named_metric and not (ranking and fits > FITS_NO)
    ):  # a named metric is a fit (J3): no picker
        dec.update(outcome="needs_choice", remaining=[("chain", list(CHAINS))])
        return dec
    unclear: list[tuple[str, list[str]]] = []
    if "mode" in answers:
        ok, info = choice_ok(answers["mode"])
        dec["checks"]["mode"] = info
        # unclear: the parser's question type decides (a status / compare question is a lookup)
        dec["mode"] = info["pick"] if ok else _mode_of(intent)
        if "lookup" in answers:
            okl, infol = choice_ok(answers["lookup"])
            dec["checks"]["lookup"] = infol
            dec["lookup"] = infol["pick"] if okl else "metric_total"
            if dec["lookup"] in ("top_products", "metric_total", "top_decliners") and (
                DECLINE_WORDS.search(
                    fold(f"{intent.get('metric_phrase') or ''} {intent.get('raw_text') or ''}")
                )
            ):
                dec["lookup"] = "top_decliners"  # "giảm mạnh nhất" is a decline, not top by GMV
    for k in ("chain", "metric", "window", "scope"):
        if k not in answers:
            continue
        ok, info = choice_ok(answers[k])
        dec["checks"][k] = info
        dec[k] = info["pick"]
        if not ok:
            unclear.append((k, info["top2"]))
    preset = window_of(intent)
    # one phrase, one window, never asked; no period named: the seller picks it (owner #113),
    # whatever the router guessed
    unclear = [x for x in unclear if x[0] != "window"]
    if preset:
        dec["window"] = preset
        dec["checks"]["window"] = {"pick": preset, "rule": "phrase"}
    else:
        dec.pop("window", None)
        dec["checks"]["window"] = {"pick": None, "rule": "no period named: asked"}
        unclear.append(("window", list(ASK_PERIODS)))
    named = named_metric_of(intent)
    if named and dec.get("mode") != "lookup":  # a named metric is never asked about (Q19)
        dec["metric"] = named
        # a metric no chain explains (the ledger's) keeps no chain: another chain's metric would
        # replace it below and the answer would be that metric's (D432)
        keep = None if named in LEDGER_METRICS else dec.get("chain")
        dec["chain"] = METRIC_CHAIN.get(named, keep)
        dec["checks"]["metric"] = {"pick": named, "rule": "phrase"}
        unclear = [x for x in unclear if x[0] not in ("chain", "metric")]
        answers = {**answers, "metric_named": {"noul": 1.0}}
    elif named and dec.get("lookup") not in LIST_LOOKUPS:
        dec["metric"] = named
        unclear = [x for x in unclear if x[0] != "metric"]
        answers = {**answers, "metric_named": {"noul": 1.0}}
    mn = answers.get("metric_named", {}).get("noul")
    if mn is not None:
        dec["checks"]["metric_named"] = {
            "noul": round(mn, 4),
            "rule": f"<={FITS_NO} -> ask which metric",
        }
        if mn <= FITS_NO and not (
            dec.get("mode") == "lookup" and dec.get("lookup") in LIST_LOOKUPS
        ):
            unclear.insert(0, ("chain", list(CHAINS)))
    pn = answers.get("product_named", {}).get("noul")
    if pn is not None:
        dec["checks"]["product_named"] = {"noul": round(pn, 4)}
    want = CHAIN_METRIC.get(dec.get("chain", ""))
    if want and dec.get("metric") and dec["metric"] != want and dec.get("mode") != "lookup":
        if dec["metric"] not in CHAIN_ALLOWED_METRICS.get(dec["chain"], set()):
            dec["checks"]["chain_metric_conflict"] = [dec["chain"], dec["metric"]]
            if dec["checks"]["chain"]["p_top"] >= 0.9:
                dec["metric"] = want
            else:
                unclear.insert(0, ("chain", dec["checks"]["chain"]["top2"]))
    if pn is not None and (
        (pn >= FITS_GO and dec.get("scope") == "shop")
        or (pn <= FITS_NO and dec.get("scope") == "product")
    ):
        dec["checks"]["scope_conflict"] = True
        dec["scope"] = "product" if pn >= FITS_GO and intent.get("product_phrase") else "shop"
    if (
        dec.get("mode") == "lookup"
        and dec.get("lookup") not in LIST_LOOKUPS
        and mn is not None
        and mn <= FITS_NO
    ):
        unclear.append(
            ("metric", ["gmv", "orders", "ctr", "ctor", "profit"])
        )  # vague lookup asks which number
    if dec.get("lookup") == "top_decliners" and lost_orders(intent):
        dec["metric"] = "orders"
    if (
        dec.get("mode") == "lookup"
    ):  # a data answer needs lookup kind + window (+ metric), never chain / scope
        drop = {"chain", "scope"} | ({"metric"} if dec.get("lookup") in LIST_LOOKUPS else set())
        unclear = [x for x in unclear if x[0] not in drop]
        dec["checks"].pop("chain_metric_conflict", None)
    period = named_period(intent)
    if unclear and named and period:
        # #112: a named metric with a named period is answered, never asked about; the router's
        # split votes only fill what the seller did not say (scope: the product named, else shop)
        for k, _ in unclear:
            if k == "scope":
                dec["scope"] = "product" if intent.get("product_phrase") else "shop"
            elif k == "window" and period != "custom":
                dec["window"] = period
        dec["checks"]["named_rule"] = {"metric": named, "period": period, "dropped": unclear}
        unclear = []
    if names_product(intent) and dec.get("lookup") not in LIST_LOOKUPS:
        # the parser's typed slot wins (like metric_key): a named product scopes the figure,
        # never the shop total under the product's name (paid sample 27/11: 15 shop orders
        # answered for "đơn hàng găng tay")
        if dec.get("scope") != "product":
            dec["checks"]["scope_product_phrase"] = {"was": dec.get("scope")}
        dec["scope"] = "product"
        unclear = [x for x in unclear if x[0] != "scope"]
    order = ["chain", "metric", "window", "scope"]
    unclear.sort(key=lambda u: order.index(u[0]))
    if unclear:
        dec.update(outcome="needs_choice", remaining=unclear)
    else:
        dec["outcome"] = "go"
    return dec


# ------------------------------------------------------------------ needs_choice


QUESTION_VI = {
    "chain": "Bạn muốn tìm hiểu chỉ số nào?",
    "metric": "Bạn muốn xem chỉ số nào?",
    "window": "Bạn muốn so sánh khoảng thời gian nào?",
    "product": "Bạn muốn nói sản phẩm nào?",
    # a split scope vote used to raise KeyError here (the item had no question)
    "scope": "Bạn muốn xem cả shop hay một sản phẩm?",
}
SCOPE_VI = {"shop": "Cả shop", "product": "Một sản phẩm"}
NO_FULL_DAY_VI = "Tuần này chưa có ngày nào đủ số liệu. Xem tuần trước?"
NO_FULL_MONTH_DAY_VI = "Tháng này chưa có ngày nào đủ số liệu. Xem tháng trước?"
CHAIN_VI = {
    "orders_change": "Đơn hàng",
    "ctr_change": "CTR",
    "ctor_change": "Tỷ lệ chuyển đổi (CTOR)",
    "gmv_change": "GMV",
    "profit_change": "Lợi nhuận / biên lợi nhuận",
    "ads_change": "Quảng cáo (chi phí, ROAS)",
    "cost_change": "Chi phí marketing",
}


def options_vi(
    item: str,
    values: list[str],
    labels: LabelTable,
    as_of: date,
    names: dict[str, str] | None = None,
    latest: date | None = None,
    sale_aware: bool = False,
) -> list[dict[str, str]]:
    out = []
    for v in values:
        if item == "chain":
            label = CHAIN_VI.get(v, v)
        elif item == "metric":
            label = labels.metric(v)
        elif item == "scope":
            label = SCOPE_VI.get(v, v)
        elif item == "window" and v == OTHER_PERIOD:
            label = OTHER_PERIOD_VI
        elif item == "window" and v in ASK_PERIODS and v in PERIOD_VI:
            label = PERIOD_VI[v]  # the period question: the "more" buttons' names (owner #113)
        elif item == "window":
            label = build_windows(
                v, anchor_for(v, as_of, latest), sale_aware=sale_aware
            ).label()  # real dates (U5a)
        else:
            label = (names or {}).get(v, v)
        out.append({"label_vi": label, "value": v})
    return out


def _months_chip(item: str, intent: dict[str, Any]) -> list[dict[str, str]]:
    """The months the seller named, as the first chip of the period question."""
    months = split_months(intent.get("named_month")) if item == "window" else []
    if len(months) < 2:
        return []
    names = " và ".join(f"tháng {m}" for _, m in months)
    return [{"label_vi": names.capitalize(), "value": "named_month_vs_previous"}]


def needs_choice_event(
    dec: dict[str, Any],
    intent: dict[str, Any],
    labels: LabelTable,
    as_of: date,
    turns: int = 0,
    names: dict[str, str] | None = None,
    latest: date | None = None,
) -> dict[str, Any]:
    """The event + the `pending` state that lets the engine resume in code (no new Jev call)."""
    item, values = dec["remaining"][0]
    pending = {
        "intent": intent,
        "dec": {k: v for k, v in dec.items() if k not in ("remaining", "outcome")},
        "remaining": [[i, list(v)] for i, v in dec["remaining"]],
        "turns": turns,
    }
    return {
        "type": "needs_choice",
        "item": item,
        "question_vi": QUESTION_VI[item],
        "options": _months_chip(item, intent)
        + options_vi(item, values, labels, as_of, names, latest, True),
        "pending": pending,
    }


def other_period(text: str | None, as_of: date) -> tuple[str, dict[str, Any]] | None:
    """The period the seller typed after "Khoảng khác": (window preset, the intent fields it
    sets), or None when the words name no usable period. Only the fields the period needs are
    set; the ask and every other slot of the saved intent stay as they were."""
    if not (text or "").strip():
        return None
    if two := named_months_of(text, as_of):
        return "named_month_vs_previous", {"named_month": ",".join(two)}
    preset = window_from_phrase(text)
    if preset is None:
        return None
    return preset, ({"time_phrase": text} if preset == LAST_N else {})


def resume(
    pending: dict[str, Any],
    choice: dict[str, Any],
    text: str | None = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Apply the seller's tap to the saved routing state. Returns the decision (go / needs_choice
    again). `text` is the period typed after the "Khoảng khác" tap."""
    dec = dict(pending["dec"])
    item, value = choice["item"], choice["value"]
    if item == "window" and value == OTHER_PERIOD:
        typed = other_period(text, as_of or date.today())
        if typed is None:  # no usable period in the words: ask again
            return {**dec, "outcome": "needs_choice", "remaining": pending["remaining"], "turns": 0}
        value = typed[0]
    if item in {i for i, _ in pending["remaining"]}:  # a tap answers its own question only
        dec[item] = value
    if item == "product":
        dec["item_id"] = value
        dec["scope"] = "product"
    rest = [(i, v) for i, v in pending["remaining"] if i != item]
    turns = pending.get("turns", 0) + 1
    period = [(i, v) for i, v in rest if i == "window" and not dec.get("window")]
    if rest and turns < MAX_CLARIFY_TURNS:
        dec.update(outcome="needs_choice", remaining=rest)
    elif period:  # owner #113: the period is the seller's, never the best guess
        dec.update(outcome="needs_choice", remaining=period)
    else:
        dec["outcome"] = "go"  # max 2 clarifying turns, then go with the best pick
    dec["turns"] = turns
    return dec


# ------------------------------------------------------------------ product resolution (J3)


#: at most this many word pairs of the seller's message are looked up in the catalog
_TEXT_PAIRS = 16
#: words of the question itself (period, ads, lãi / lỗ), without accents: a pair made only of
#: them never names a product ("7 ngày qua lãi hay lỗ" matched a listing holding "qua lại")
_QUESTION_WORDS = frozenset(
    "bao nhieu chi dang dich dvht hay hien hom khong kia lai lo loi ngay nay nhuan phi qc qua "
    "quang cao sau shop thang thi truoc tu tuan vu".split()
)


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text)


def _run_in(run: list[str], name_words: list[str]) -> bool:
    n = len(run)
    return any(name_words[i : i + n] == run for i in range(len(name_words) - n + 1))


async def product_in_text(data: DataPort, intent: dict[str, Any]) -> str | None:
    """The product the seller's own words name when the parser left it in no slot (paid sample
    29/11: "don hang gang tay tuan nay" answered the shop's 15 orders, not the product's 6):
    the longest run of two or more consecutive words (accent-insensitive) that is also a run of
    words in a listing's name, in the seller's spelling. Only for a one-intent data question
    with no product, ranking or advice; None when no listing's name has such a run."""
    if (
        intent.get("question_type") not in ("status", "why_changed", "compare")
        or names_product(intent)
        or intent.get("item_id")
        or ranking_of(intent) != "none"
        or wants_advice(intent)
    ):
        return None
    said = _words(str(intent.get("raw_text") or ""))
    keys = [fold(w) for w in said]
    pairs = [
        i
        for i in range(len(keys) - 1)
        if not (keys[i].isdigit() or keys[i + 1].isdigit())
        and not {keys[i], keys[i + 1]} <= _QUESTION_WORDS
        and len(keys[i]) >= 2
        and len(keys[i + 1]) >= 2
    ][:_TEXT_PAIRS]
    hit: dict[int, list[list[str]]] = {}  # pair start -> the matching listings' name words
    for i in pairs:
        names = [
            _words(fold(str(c.get("name") or "")))
            for c in await data.catalog_search(f"{said[i]} {said[i + 1]}")
        ]
        names = [n for n in names if _run_in(keys[i : i + 2], n)]
        if names:
            hit[i] = names
    best: tuple[int, int] | None = None  # (start, length)
    for i in sorted(hit):
        n = 2  # extend the pair while one listing's name still has the longer run
        while i + n < len(keys) and any(_run_in(keys[i : i + n + 1], w) for w in hit[i]):
            n += 1
        if best is None or n > best[1]:
            best = (i, n)
    if best is None or _NOT_A_PRODUCT.search(" ".join(keys[best[0] : best[0] + best[1]])):
        return None
    return " ".join(said[best[0] : best[0] + best[1]])


async def resolve_product(
    data: DataPort, jev: JevPort, intent: dict[str, Any]
) -> tuple[dict[str, Any], Usage]:
    """catalog search in code: 1 match -> use; 2+ -> the seller picks (a listing named exactly
    is the one); 0 -> closest 3. Paid sample 29/11: two listings matched "tự hủy" and the
    router's sure pick answered one of them; a phrase two products share is the seller's to
    choose, never a guess (`jev` stays in the signature for the ports)."""
    del jev
    phrase = (intent.get("product_phrase") or "").strip()
    cands = await data.catalog_search(phrase) if phrase else []
    exact = [c for c in cands if fold(str(c.get("name") or "")).strip() == fold(phrase)]
    if len(cands) == 1 or len(exact) == 1:
        hit = cands[0] if len(cands) == 1 else exact[0]
        return {"status": "found", "item_id": hit["item_id"], "name": hit["name"]}, Usage()
    if len(cands) >= 2:
        return {
            "status": "ambiguous",
            "options": [
                {"item_id": c["item_id"], "name": (c.get("name") or c["item_id"])[:200]}
                for c in cands[:3]
            ],
        }, Usage()
    words = sorted(re.split(r"\s+", phrase), key=len, reverse=True)[:1]
    near = await data.catalog_search(words[0]) if words and words[0] else []
    return {
        "status": "none",
        "options": [{"item_id": c["item_id"], "name": c.get("name")} for c in near[:3]],
    }, Usage()
