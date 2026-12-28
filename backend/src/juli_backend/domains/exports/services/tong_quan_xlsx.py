"""The Tổng quan export: a pure builder, plain dataclasses in, an openpyxl Workbook / bytes out.

Sheets: "Tổng quan" (the shop's numbers, this period vs the previous), "Lợi nhuận" (shop level:
revenue lines and the profit bridge, one cost per line, see ``profit_bridge``), "Theo kênh"
(Organic / Quảng cáo / Tiếp thị liên kết), "Theo ngày", "Theo sản phẩm", "Theo SKU". No Kế hoạch
baseline or goal: those are in the Kế hoạch export (UI grill G21).

Every number is an input; the ratios (AOV, CTR, CTOR, % GMV, ROI, Thay đổi, % đạt) and the
totals are Excel formulas over the cells of the sheet, so the file recomputes when a figure is
edited. ``fullCalcOnLoad`` is set and ``save_bytes`` caches each formula's computed result beside
it, so the figures show in a viewer that does not calculate. Only Excel-2007 functions. The last
sheet, "Ghi chú" (``notes_sheet``), says how each core metric is computed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from openpyxl import Workbook

from juli_backend.domains.exports.services import notes_sheet
from juli_backend.domains.exports.services import report_sheets as rs
from juli_backend.domains.exports.services._style import (
    DATE,
    FONT,
    INT,
    MONEY,
    PCT,
    POINTS,
    TITLE,
    col,
    finish,
    header,
    new_workbook,
    put,
    save_bytes,
    widths,
)
from juli_backend.domains.exports.services.profit_bridge import ProfitBridge
from juli_backend.domains.exports.services.report_calc import (
    COVER_DAYS,
    DASH,
    LEAD_DAYS,
    PREV_MONTH,
    PREV_PERIOD,
)
from juli_backend.services.metrics.registry import METRICS, source_label
from juli_backend.services.shopee_analytics import cost_rules
from juli_backend.services.shopee_profit import registry_ratios as ratios

CHANNELS = ("organic", "ads", "affiliate")
CHANNEL_LABELS = {"organic": "Organic", "ads": "Quảng cáo", "affiliate": "Tiếp thị liên kết"}
#: v10 §6.7 rule 2: the named overlap line (registry ``channel_overlap_gmv``), the same key as the
#: screen's row; organic + ads + TTLK − it = the shop total
OVERLAP = "channel_overlap"
OVERLAP_LABEL = METRICS["channel_overlap_gmv"].short_vi
SHOP_ROW_LABEL = "Cả shop"
#: what the "Cả shop" row holds: the shop's figures minus the products' (ads and costs that no
#: product owns, order lines without a product)
SHOP_ROW_NAME = "Cả shop — quảng cáo và chi phí chưa gán sản phẩm"
#: owner #103 10a: the orders cancelled after Shopee confirmed them: inside the shop total, in no
#: product, their own row (only when non-zero)
CANCELLED_ROW_ID = "Đơn hủy"
CANCELLED_ROW_NAME = "Đơn hủy sau xác nhận"
#: the labels of the metrics that have a registry entry come from the registry (owner 2026-11-20:
#: the backend is the source of truth, the Excel follows it)
ROI_LABEL = METRICS["roi"].label_vi
COST_LABEL = METRICS["cost_marketing"].label_vi
MARGIN_LABEL = METRICS["margin"].label_vi
#: decision #44: ROI = Lợi nhuận ÷ Tổng chi phí (giá vốn + đóng gói + phí + vận chuyển + QC + AFF
#: + Ưu đãi + khác), one row below the notes; Chi phí marketing stays the combined cost row
COST_TOTAL_LABEL = METRICS["cost_total"].label_vi
#: decision #51: the ladder's subtotals are EXPORT-ONLY (the screen shows Lợi nhuận ròng)
PROFIT_LABEL = METRICS["profit"].label_vi
GROSS_LABEL = METRICS["gross_profit"].label_vi
CONTRIBUTION_LABEL = METRICS["contribution"].label_vi
MARGIN_GROSS_LABEL = METRICS["margin_gross"].label_vi
MARGIN_CONTRIBUTION_LABEL = METRICS["margin_contribution"].label_vi
#: the margin's base is a component, which has no label of its own in the registry
BASE_LABEL = notes_sheet.COMPONENT_LABELS["net_revenue_known"]

SHEET_OVERVIEW = "Tổng quan"
SHEET_CHANNEL = "Theo kênh"
SHEET_DAY = "Theo ngày"
SHEET_PRODUCT = "Theo sản phẩm"
SHEET_SKU = "Theo SKU"
SHEET_PROFIT = "Lợi nhuận"
#: the offers are part of Chi phí marketing (registry cost_marketing = QC + TTLK + Ưu đãi)
OFFER_LABEL = "Ưu đãi của shop (đ)"


@dataclass
class Channel:
    """One channel of one period. ``None`` = no data (the cell stays empty)."""

    views: float | None = None
    clicks: float | None = None
    orders: float | None = None
    gmv: float | None = None
    cost: float | None = None
    #: P7 (#46 / #49): the channel's Lợi nhuận ròng from the profit split (``channel_split.
    #: profit_split``); ``None`` = no split (the sheet then uses the shop-margin formula)
    profit: float | None = None
    #: the split says this channel's cost and profit are unknown (ad spend without ad sales):
    #: "—", never 0 and never the shop-margin formula
    split_unknown: bool = field(default=False, kw_only=True)


@dataclass
class Figures:
    """One scope (shop or product) over one period."""

    channels: dict[str, Channel] = field(default_factory=dict)
    gmv: float | None = None
    orders: float | None = None
    profit: float | None = None
    ads_cost: float | None = None
    aff_cost: float | None = None
    offer_cost: float | None = None
    #: the margin base (registry ``net_revenue_known``): the buyer paid, after output VAT, of the
    #: orders whose every cost is known; ``None`` = unknown (the margin is then "—")
    net_revenue_known: float | None = None
    #: "overlay" (Seller Centre's ads overlay) | "report" (ads report): the basis of the Quảng cáo
    #: GMV; periods on different bases do not compare ("—")
    ads_basis: str | None = None
    #: decision #44: Tổng chi phí of the scope (registry ``cost_total``, ``channel_split.kpis_of``);
    #: ``None`` = unknown (the ROI is then "—", never ÷ the marketing cost alone)
    cost_total: float | None = None
    #: decision #51: Lợi nhuận gộp / đóng góp of the scope (registry ladder, export-only)
    gross_profit: float | None = None
    contribution: float | None = None
    #: P7: the shop's remainder no product owns (ads of no product + other marketing): its cost
    #: and its profit (−cost); ``None`` = no profit split
    rest_cost: float | None = None
    rest_profit: float | None = None
    #: the split's own total cost and profit (the "Tổng" row while a channel's are unknown)
    split_cost: float | None = None
    split_profit: float | None = None

    def channel(self, key: str) -> Channel:
        return self.channels.get(key) or Channel()


@dataclass
class DayRow:
    day: date
    gmv: dict[str, float | None]
    orders: dict[str, float | None]
    ads_cost: float | None = None
    aff_cost: float | None = None
    offer_cost: float | None = None
    profit: float | None = None
    #: the day's own GMV / orders (the stored daily order totals): what the GMV / Đơn columns
    #: show, so the days add up to the period even on a day without traffic-source rows
    total_gmv: float | None = None
    total_orders: float | None = None


@dataclass
class ProductRow:
    product_id: str
    name: str
    now: Figures
    prev: Figures
    cause: str = DASH
    fix: str = DASH


@dataclass
class SkuRow:
    """One SKU of the "Theo SKU" sheet; ``None`` = unknown (the cell stays empty)."""

    sku: str
    variation: str | None
    product_name: str
    units: float | None = None
    revenue: float | None = None
    profit: float | None = None
    stock: float | None = None
    #: units / day and days of stock left as the stock alert forecasts them (None = no forecast)
    rate: float | None = None
    days_left: float | None = None
    #: units per variation of a combo SKU ("G500001×10" -> sku "G500001", combo 10)
    combo: float | None = None


@dataclass
class TongQuanData:
    shop_name: str
    start: date
    end: date
    prev_start: date
    prev_end: date
    now: Figures
    prev: Figures
    days: list[DayRow] = field(default_factory=list)
    #: one row per product, then the "Cả shop" row (shop minus the products), so the product
    #: sheet's Tổng row equals the shop
    products: list[ProductRow] = field(default_factory=list)
    platform: str = "Shopee"
    #: set at the Sản phẩm level: the sheets then hold this product only
    product_name: str | None = None
    product_id: str | None = None
    skus: list[SkuRow] = field(default_factory=list)
    #: ``PREV_MONTH`` (the previous calendar month) or ``PREV_PERIOD`` (the same-length period)
    prev_kind: str = PREV_PERIOD
    #: Mục tiêu: the Kế hoạch's expected GMV / lợi nhuận of the period (``None`` = no plan)
    goal_gmv: float | None = None
    goal_profit: float | None = None
    months: list[rs.MonthRow] = field(default_factory=list)
    koc: list[rs.KocRow] = field(default_factory=list)
    affiliate_share: rs.AffiliateShare | None = None
    analysis: list[rs.AnalysisRow] = field(default_factory=list)
    #: the "Lợi nhuận" sheet (shop level only; ``None`` = no sheet)
    bridge: ProfitBridge | None = None
    #: neither period has any ad cost or ad figure: the shop runs no ads, so a blank Quảng cáo
    #: cell is not an unknown figure in the all-shops total
    no_ads: bool = False


def _d(x: date) -> str:
    return f"{x:%d/%m/%Y}"


def prev_label(data: TongQuanData) -> str:
    span = f"{_d(data.prev_start)}–{_d(data.prev_end)}"
    return f"Tháng trước ({span})" if data.prev_kind == PREV_MONTH else f"Kỳ trước ({span})"


def title_of(data: TongQuanData) -> str:
    level = f" · {data.product_name}" if data.product_name else ""
    return (
        f"TỔNG QUAN — {data.shop_name} ({data.platform}){level} · {_d(data.start)}–{_d(data.end)}"
        f" · so với {_d(data.prev_start)}–{_d(data.prev_end)}"
    )


def file_name(data: TongQuanData) -> str:
    name = data.shop_name.replace(" ", "")
    sku = f"_{data.product_id}" if data.product_id else ""
    return f"Juli_TongQuan_{name}{sku}_{data.start:%d%m%Y}_{data.end:%d%m%Y}.xlsx"


def _sum(*vals: float | None) -> float | None:
    known = [v for v in vals if v is not None]
    return sum(known) if known else None


def _div(a: float | None, b: float | None) -> float | None:
    return None if a is None or not b else a / b


def _change_vs(ref: str, prev: float | None) -> str:
    """Thay đổi = this period's cell / the previous period's value - 1; the previous value sits
    inside the formula (the file does not carry a "Kỳ trước" column)."""
    return DASH if prev is None else f'=IFERROR({ref}/{float(prev)!r}-1,"{DASH}")'


def _hide(ws, *letters: str) -> None:
    for letter in letters:
        ws.column_dimensions[letter].hidden = True


def gmv_of(fig: Figures) -> float | None:
    """GMV of a scope = Σ its channels' GMV (what Theo kênh / Theo sản phẩm show)."""
    return _sum(*(fig.channel(k).gmv for k in CHANNELS))


def cost_of(fig: Figures) -> float | None:
    """Chi phí marketing (registry ``cost_marketing``) = quảng cáo + tiếp thị liên kết + ưu đãi,
    the screen's own rule (``cost_rules.marketing_cost``): ``None`` ("—") when any of the three is
    unknown (a true 0 counts as 0)."""
    return _marketing(fig.ads_cost, fig.aff_cost, fig.offer_cost)


def _marketing(ads: float | None, affiliate: float | None, offers: float | None) -> float | None:
    got = cost_rules.marketing_cost(ads, affiliate, offers)
    return None if got is None else float(got)


# ----------------------------------------------------------------------------- Tổng quan

OVERVIEW_HEADER = [
    "Chỉ số", "Kỳ này", "% doanh thu", "Kỳ trước", "Thay đổi", "Mục tiêu (Kế hoạch)",
    "So với mục tiêu",
]  # fmt: skip
OV = {  # row of each metric on the "Tổng quan" sheet
    "gmv": 4, "orders": 5, "aov": 6, "profit": 7, "ads": 8, "aff": 9, "offer": 10, "cost": 11,
    "roi": 12, "margin": 13, "base": 14,
    "cost_total": 19,  # decision #44: below the notes; the ROI's denominator
    "reconcile": 20,  # ETL-G1 gap 1: doanh thu thực − tổng chi phí = lợi nhuận ròng
    # decision #51: the ladder's subtotals and their margins (÷ doanh thu thực), export-only
    "gross": 21, "margin_gross": 22, "contribution": 23, "margin_contribution": 24,
}  # fmt: skip
#: AD4 (owner 02/12): the workbook-only row that ties Tổng chi phí to the profit. ETL-G1 gap 1
#: (Q233 (1)): Tổng chi phí holds no Ưu đãi (the revenue is already after the offers), so no
#: add-back: doanh thu thực − Tổng chi phí = Lợi nhuận ròng
RECONCILE_LABEL = (
    f"Đối chiếu: {BASE_LABEL} (đã trừ Ưu đãi) − {COST_TOTAL_LABEL} = {PROFIT_LABEL} (đ)"
)
#: rows that are costs / profit: shown as a % of the revenue (GMV)
SHARE_ROWS = ("profit", "ads", "aff", "offer", "cost")
#: the rows Chi phí marketing sums (the registry's cost_marketing)
COST_ROWS = ("ads", "aff", "offer")


def _reg(value: Decimal | None) -> float | None:
    """A registry ratio (``Decimal`` fraction / multiple) as the sheet's float."""
    return None if value is None else float(value)


def _goal_margin(data: TongQuanData) -> float | None:
    """The goal's Biên lợi nhuận on the SAME basis as the actual one beside it (registry
    ``margin`` = profit / net_revenue_known): the goal's doanh thu thực is the goal GMV at the
    period's own net_revenue_known ÷ GMV, so goal and actual share one denominator basis."""
    now = data.now
    if not data.goal_gmv or not now.gmv or now.net_revenue_known is None:
        return None
    goal_net = data.goal_gmv * now.net_revenue_known / now.gmv
    return _reg(ratios.margin(data.goal_profit, goal_net))


def _overview_values(fig: Figures) -> dict[str, float | None]:
    cost = cost_of(fig)
    nrk = fig.net_revenue_known
    return {
        "gmv": fig.gmv, "orders": fig.orders, "aov": _reg(ratios.aov(fig.gmv, fig.orders)),
        "profit": fig.profit, "ads": fig.ads_cost, "aff": fig.aff_cost, "offer": fig.offer_cost,
        "cost": cost, "cost_total": fig.cost_total,
        "gross": fig.gross_profit, "contribution": fig.contribution,
        "margin_gross": _reg(ratios.margin_gross(fig.gross_profit, nrk)),
        "margin_contribution": _reg(ratios.margin_contribution(fig.contribution, nrk)),
        "roi": None if fig.profit is None else _reg(ratios.roi(fig.profit, fig.cost_total)),
        "margin": None if fig.profit is None else _reg(ratios.margin(fig.profit, nrk)),
        "base": nrk,
    }  # fmt: skip


def _dash(v: float | None) -> float | str:
    return DASH if v is None else v


def _overview(wb: Workbook, data: TongQuanData) -> None:
    ws = wb.create_sheet(SHEET_OVERVIEW)
    put(ws, 1, 1, title_of(data)).font = TITLE
    header(ws, 3, [*OVERVIEW_HEADER[:3], prev_label(data), *OVERVIEW_HEADER[4:]])
    rows = [
        ("gmv", "GMV — doanh thu (đ)", MONEY), ("orders", "Đơn", INT), ("aov", "AOV (đ)", MONEY),
        ("profit", f"{PROFIT_LABEL} (đ)", MONEY),
        ("ads", "Chi phí quảng cáo (Báo cáo DVHT) (đ)", MONEY),
        ("aff", "Chi phí tiếp thị liên kết (đ)", MONEY), ("offer", OFFER_LABEL, MONEY),
        ("cost", f"{COST_LABEL} (đ)", MONEY),
        ("roi", f"{ROI_LABEL} (lần)", POINTS), ("margin", MARGIN_LABEL, PCT),
        ("base", f"{BASE_LABEL} (đ)", MONEY),
        ("cost_total", f"{COST_TOTAL_LABEL} (đ)", MONEY),
        ("gross", f"{GROSS_LABEL} (đ)", MONEY), ("margin_gross", MARGIN_GROSS_LABEL, PCT),
        ("contribution", f"{CONTRIBUTION_LABEL} (đ)", MONEY),
        ("margin_contribution", MARGIN_CONTRIBUTION_LABEL, PCT),
    ]  # fmt: skip
    prev = _overview_values(data.prev)
    now = _overview_values(data.now)
    goals = {"gmv": data.goal_gmv, "profit": data.goal_profit}
    goals["margin"] = _goal_margin(data)
    g = OV["gmv"]
    for key, label, fmt in rows:
        r = OV[key]
        put(ws, r, 1, label)
        if key == "aov":
            v: object = f'=IFERROR(B{OV["gmv"]}/B{OV["orders"]},"{DASH}")'
        elif key == "cost":
            v = DASH if now[key] is None else f"=SUM(B{OV['ads']}:B{OV['offer']})"
        elif key == "roi":
            v = f'=IFERROR(B{OV["profit"]}/B{OV["cost_total"]},"{DASH}")'
        elif key in ("margin_gross", "margin_contribution"):
            src = OV["gross" if key == "margin_gross" else "contribution"]
            v = (
                f"=IF(AND(ISNUMBER(B{src}),ISNUMBER(B{OV['base']})),"
                f'IFERROR(B{src}/B{OV["base"]},"{DASH}"),"{DASH}")'
            )
        elif key == "margin":
            b = OV["base"]
            v = (
                f"=IF(AND(ISNUMBER(B{OV['profit']}),ISNUMBER(B{b})),"
                f'IFERROR(B{OV["profit"]}/B{b},"{DASH}"),"{DASH}")'
            )
        else:
            v = _dash(now[key])
        put(ws, r, 2, v, fmt)
        if key in SHARE_ROWS:
            put(ws, r, 3, f'=IF(ISNUMBER(B{r}),IFERROR(B{r}/B${g},"{DASH}"),"{DASH}")', PCT)
        elif key == "gmv":
            put(ws, r, 3, 1.0, PCT)
        put(ws, r, 4, _dash(prev[key]), fmt)
        if key in ("margin", "margin_gross", "margin_contribution"):  # a rate: change in points
            put(ws, r, 5, f'=IF(AND(ISNUMBER(B{r}),ISNUMBER(D{r})),B{r}-D{r},"{DASH}")', PCT)
        else:
            put(
                ws, r, 5,
                f'=IF(AND(ISNUMBER(B{r}),ISNUMBER(D{r})),IFERROR(B{r}/D{r}-1,"{DASH}"),"{DASH}")',
                PCT,
            )  # fmt: skip
        if key in goals and goals[key] is not None:
            put(ws, r, 6, _dash(goals[key]), fmt)
            if key == "margin":
                put(ws, r, 7, f'=IF(AND(ISNUMBER(B{r}),ISNUMBER(F{r})),B{r}-F{r},"{DASH}")', PCT)
            else:
                put(
                    ws, r, 7,
                    f'=IF(AND(ISNUMBER(B{r}),ISNUMBER(F{r})),IFERROR(B{r}/F{r},"{DASH}"),"{DASH}")',
                    PCT,
                )  # fmt: skip
        else:
            put(ws, r, 6, DASH)
            put(ws, r, 7, DASH)
    r = OV["reconcile"]
    put(ws, r, 1, RECONCILE_LABEL)
    for letter in ("B", "D"):
        cb, ct = (f"{letter}{OV[k]}" for k in ("base", "cost_total"))
        v = f'=IF(AND(ISNUMBER({cb}),ISNUMBER({ct})),{cb}-{ct},"{DASH}")'
        put(ws, r, 2 if letter == "B" else 4, v, MONEY)
    note = OV["base"] + 2
    put(
        ws,
        note,
        1,
        "Thay đổi của Biên lợi nhuận tính bằng điểm %; So với mục tiêu = Kỳ này ÷ Mục tiêu.",
    )
    put(
        ws,
        note + 1,
        1,
        "Mục tiêu = kết quả Juli dự kiến khi áp dụng các thẻ của Kế hoạch; “—” = chưa có kế hoạch.",
    )
    widths(ws, [40, 16, 12, 24, 12, 20, 16])
    finish(ws, "B4")


# ----------------------------------------------------------------------------- Lợi nhuận

PROFIT_HEADER = ["Khoản", "Số tiền (đ)", "% doanh thu", "Số đơn", "Nguồn số liệu"]
#: the profit block's first row: revenue, then one row per cost, then the profit and the margin
PROFIT_COSTS = (
    ("fees", "− Phí Shopee (phí cố định, dịch vụ, thanh toán)", "fees_real_pct", "file thu nhập"),
    ("cogs", "− Giá vốn (đã trừ VAT đầu vào)", "cogs_real_pct", "giá vốn shop nhập"),
    ("packaging", "− Đóng gói", "packaging_real_pct", "Thông số shop"),
    ("commission", "− Hoa hồng tiếp thị liên kết (AFF)", None, "file thu nhập / đơn hàng"),
    ("shipping_other", "− Vận chuyển shop chịu và chi phí khác trên sàn", None, "file thu nhập"),
    ("ads", "− Quảng cáo (mọi ngày, cả ngày không có đơn)", None, "Báo cáo DVHT / Connector"),
    ("other_marketing", "− Chi phí marketing khác", None, "Thông số shop"),
)
#: decision #44 / #51: the bridge in ladder order -- each group's costs, then its subtotal:
#: Lợi nhuận gộp (− giá vốn − đóng gói), Lợi nhuận đóng góp (− phí − vận chuyển ròng), Lợi
#: nhuận ròng (− QC − AFF − marketing khác = the screen's profit)
PROFIT_LADDER = (
    (("cogs", "packaging"), "gross"),
    (("fees", "shipping_other"), "contribution"),
    (("ads", "commission", "other_marketing"), "profit"),
)


def _source(real_pct: float | None, what: str) -> str:
    if real_pct is None:
        return what
    if real_pct >= 100:
        return f"Thật ({what})"
    if real_pct <= 0:
        return "Giả định — chưa nhập" if what == "Thông số shop" else f"Giả định ({what})"
    return f"Thật {real_pct:.1f} % ({what}), còn lại giả định".replace(".", ",")


def _profit(wb: Workbook, data: TongQuanData, b: ProfitBridge) -> None:
    """Doanh thu, then the profit ladder line by line (see ``profit_bridge``): Lợi nhuận gộp,
    Lợi nhuận đóng góp, Lợi nhuận ròng (= the screen's profit), each a subtotal."""
    ws = wb.create_sheet(SHEET_PROFIT)
    put(ws, 1, 1, title_of(data)).font = TITLE
    header(ws, 3, PROFIT_HEADER)
    r = 4
    put(ws, r, 1, "DOANH THU", bold=True)
    # GMV - cancelled - in transit - refunds (only while the headline is Shopee's own total,
    # which still holds them; the sale lines leave them out) = the delivered orders' GMV
    # every source line below is read from the registry (SourceSpec), never a hand-written "file
    # đơn hàng"; the refund value is a dash (never 0) until a refund line or returned total exists
    refunds = (
        (
            (
                f"− {METRICS['refund_gmv'].label_vi}",
                None if b.refund_gmv is None else -b.refund_gmv,
                b.refund_orders if b.refund_gmv is not None else None,
                source_label("refund_gmv"),
            ),
        )
        if b.refunds_in_gmv
        else ()
    )
    unknown_row = (  # only a window that has such an order (no empty row on a clean shop)
        ((f"− {METRICS['unknown_status_gmv'].label_vi}",
          None if b.derived_unknown else -b.unknown_status_gmv,
          b.unknown_status_orders, source_label("unknown_status_gmv")),)
        if b.unknown_status_orders
        else ()
    )  # fmt: skip
    top = (
        ("GMV (giá trị đơn đặt)", b.gmv, b.orders, source_label("gmv")),
        (f"− {METRICS['cancelled_gmv'].label_vi}", None if b.lost_unknown else -b.lost_gmv,
         None if b.lost_unknown else b.lost_orders, source_label("cancelled_gmv")),
        (f"− {METRICS['in_transit_gmv'].label_vi}", None if b.derived_unknown else -b.pending_gmv,
         b.pending_orders,
         source_label("in_transit_gmv")),
        *refunds,
        *unknown_row,
        (f"{METRICS['delivered_revenue'].label_vi} (khách trả, gồm VAT)", b.paid_success,
         b.success_orders, source_label("delivered_revenue")),
        # the same figure as the Tổng quan sheet's ưu đãi row: unknown there is unknown here
        ("Ưu đãi của shop (thuộc chi phí marketing)", data.now.offer_cost, None, "file đơn hàng"),
        ("Thực nhận từ Shopee (đơn có file thu nhập)", b.payout, b.payout_orders,
         source_label("payout")),
    )  # fmt: skip
    for label, value, orders, src in top:
        r += 1
        put(ws, r, 1, label)
        put(ws, r, 2, _dash(value), MONEY)
        put(ws, r, 4, DASH if orders is None else orders, INT)
        put(ws, r, 5, src)
    r += 2
    share = (
        "" if b.known_gmv_share_pct is None
        else f", {b.known_gmv_share_pct:.1f} % GMV".replace(".", ",")
    )  # fmt: skip
    unknown = f", {b.unknown_orders} đơn chưa rõ" if b.unknown_orders else ""  # T8-7
    put(ws, r, 1, f"LỢI NHUẬN ({b.known_orders} đơn đủ chi phí{share}{unknown})", bold=True)
    r += 1
    base = r
    put(ws, r, 1, "Doanh thu tính lợi nhuận (sau VAT đầu ra)")
    put(ws, r, 2, b.revenue, MONEY)
    put(ws, r, 3, 1.0, PCT)
    put(ws, r, 4, b.known_orders, INT)
    put(ws, r, 5, f"đã trừ VAT đầu ra {b.vat_output:,.0f}đ".replace(",", "."))
    costs = {key: (label, pct_key, what) for key, label, pct_key, what in PROFIT_COSTS}
    ok = b.profit is not None and b.ads is not None
    levels_ok = not b.withheld  # R1: gộp, đóng góp and ròng are "—" outside 70-100 %
    subtotal_label = {"gross": GROSS_LABEL, "contribution": CONTRIBUTION_LABEL,
                      "profit": PROFIT_LABEL}  # fmt: skip
    prev_total = base  # the row the next subtotal starts from (revenue, then each subtotal)
    profit = base
    for keys, total_key in PROFIT_LADDER:
        first = r + 1
        for key in keys:
            label, pct_key, what = costs[key]
            value = getattr(b, key)
            if key == "other_marketing" and not value:
                continue
            r += 1
            put(ws, r, 1, label)
            put(ws, r, 2, _dash(None if value is None else -value if value else 0.0), MONEY)
            put(ws, r, 3, f'=IFERROR(-B{r}/B${base},"{DASH}")', PCT)
            src = _source(getattr(b, pct_key) if pct_key else None, what)
            if key == "ads" and b.ads_no_order_days:
                src += f"; gồm {b.ads_no_order_days:,.0f}đ ngày không có đơn".replace(",", ".")
            put(ws, r, 5, src)
        r += 1
        # a subtotal = the previous subtotal (or the revenue) + this group's (negative) costs
        formula = f"=B{prev_total}+SUM(B{first}:B{r - 1})" if r - 1 >= first else f"=B{prev_total}"
        ladder_ok = levels_ok and (ok or total_key != "profit")
        put(ws, r, 1, f"{subtotal_label[total_key]}", bold=True)
        put(ws, r, 2, formula if ladder_ok else DASH, MONEY, bold=True)
        put(ws, r, 3, f'=IFERROR(B{r}/B${base},"{DASH}")' if ladder_ok else DASH, PCT, bold=True)
        prev_total = r
        profit = r
    r += 1
    put(ws, r, 1, MARGIN_LABEL, bold=True)
    put(ws, r, 2, f'=IFERROR(B{profit}/B{base},"{DASH}")' if ok else DASH, PCT, bold=True)
    r += 2
    notes = (
        f"{GROSS_LABEL} = doanh thu − giá vốn − đóng gói; {CONTRIBUTION_LABEL} = {GROSS_LABEL} "
        f"− phí sàn − vận chuyển; {PROFIT_LABEL} = {CONTRIBUTION_LABEL} − quảng cáo − hoa hồng "
        "tiếp thị liên kết − marketing khác, bằng lợi nhuận trên màn hình Tổng quan.",
        "Chỉ tính đơn đã giao có đủ chi phí; đơn hủy, đơn đang hoàn và đơn chưa có kết quả "
        "không vào lợi nhuận.",
        "Giá bán và giá vốn đã gồm VAT: doanh thu trừ VAT đầu ra, giá vốn trừ VAT đầu vào.",
    )
    for i, text_ in enumerate(notes):
        put(ws, r + i, 1, text_)
    widths(ws, [58, 16, 12, 10, 52])
    finish(ws, "B4")


# ----------------------------------------------------------------------------- Theo kênh

#: rows: Organic, Quảng cáo, TTLK = 4..6; Ưu đãi; Tổng. A period that carries the named overlap
#: line (v10 §6.7 rule 2) gets it at row 7, one row above the Ưu đãi row (``_channel_rows``)
CH_FIRST, CH_OFFER, CH_TOTAL = 4, 7, 8
CH_HEADER = [
    "Kênh", "GMV (đ)", "% GMV", "Thay đổi", "Đơn", "AOV (đ)", "Chi phí (đ)", ROI_LABEL,
    "Chi phí / doanh thu", "Lợi nhuận kênh (đ)",
]  # fmt: skip
CH_LABELS = {**CHANNEL_LABELS, "ads": "Quảng cáo (Lưu lượng / Báo cáo DVHT)"}
REST_LABEL = "Cả shop — quảng cáo chưa gán sản phẩm và marketing khác"
CH_SPLIT_NOTE = (
    "Chi phí kênh = quảng cáo / hoa hồng của kênh + ưu đãi của kênh. TTLK = các dòng đơn tiếp thị "
    "liên kết; Quảng cáo = báo cáo DVHT; GMV trùng kênh = phần Quảng cáo và TTLK cùng ghi nhận "
    "(trừ ra); Organic = phần còn lại. Lợi nhuận kênh = lợi nhuận đóng góp − quảng cáo − hoa "
    "hồng; các dòng cộng lại bằng lợi nhuận của shop."
)
CH_NOTE = (
    "Lợi nhuận kênh = GMV kênh × biên lợi nhuận của shop trước chi phí marketing "
    "((lợi nhuận + chi phí marketing) ÷ GMV) − chi phí của kênh; dòng Ưu đãi nhận phần ưu đãi "
    "của shop, các dòng cộng lại bằng lợi nhuận của shop. Thay đổi = “—” khi kỳ trước tính kênh "
    "Quảng cáo trên cơ sở khác."
)


def basis_differs(now: Figures, prev: Figures) -> bool:
    """The two periods read the Quảng cáo GMV from different bases (so Organic, which is what is
    left, is not comparable either)."""
    return (
        now.ads_basis is not None
        and prev.ads_basis is not None
        and (now.ads_basis != prev.ads_basis)
    )


def _channel_rows(data: TongQuanData) -> tuple[int | None, int, int]:
    """(overlap row or None, Ưu đãi row, Tổng row) of the Theo kênh sheet."""
    if OVERLAP in data.now.channels:
        return CH_OFFER, CH_OFFER + 1, CH_TOTAL + 1
    return None, CH_OFFER, CH_TOTAL


def _channels(wb: Workbook, data: TongQuanData) -> None:
    ws = wb.create_sheet(SHEET_CHANNEL)
    over_r, offer_r, total_r = _channel_rows(data)
    put(ws, 1, 1, title_of(data)).font = TITLE
    header(ws, 3, CH_HEADER)
    prev_gmvs = [data.prev.channel(k).gmv for k in CHANNELS]
    prev_total = data.prev.gmv if None in prev_gmvs else _sum(*prev_gmvs)
    #: the GMV / Đơn totals stay the shop's own when a channel is unknown (never a part's sum)
    own_total = {
        c: total
        for c, total, parts in (
            (2, data.now.gmv, [data.now.channel(k).gmv for k in CHANNELS]),
            (5, data.now.orders, [data.now.channel(k).orders for k in CHANNELS]),
        )
        if None in parts
    }
    split = data.now.rest_cost is not None
    parts = [data.now.channel(k) for k in CHANNELS]
    split_unknown = any(c.split_unknown for c in parts)
    #: each channel's cost; ``None`` = unknown. Organic has none (0) unless the split says unknown
    costs = [
        c.cost
        if c.cost is not None
        else (0.0 if key == "organic" and not c.split_unknown else None)
        for key, c in zip(CHANNELS, parts, strict=True)
    ]
    rest_cost = data.now.rest_cost if split else data.now.offer_cost  # the offer_r row's cost
    if split_unknown:
        own_total[7] = data.now.split_cost
    elif None in (*costs, rest_cost):
        own_total[7] = None
    if split_unknown or split:
        if split_unknown or data.now.rest_profit is None or any(c.profit is None for c in parts):
            own_total[10] = data.now.split_profit
    elif not data.now.gmv or None in (
        data.now.profit,
        cost_of(data.now),
        *costs,
        *(c.gmv for c in parts),
    ):  # a channel's profit is then unknown: the total stays the shop's own
        own_total[10] = data.now.profit
    differs = basis_differs(data.now, data.prev)
    ov = f"'{SHEET_OVERVIEW}'!"
    margin0 = f"({ov}$B${OV['profit']}+{ov}$B${OV['cost']})/{ov}$B${OV['gmv']}"
    for i, key in enumerate(CHANNELS):
        r = CH_FIRST + i
        ch = data.now.channel(key)
        put(ws, r, 1, CH_LABELS[key])
        put(ws, r, 2, _dash(ch.gmv), MONEY)
        comparable = not (differs and key in ("organic", "ads"))
        put(ws, r, 4, _change_vs(f"B{r}", data.prev.channel(key).gmv) if comparable else DASH, PCT)
        put(ws, r, 5, _dash(ch.orders), INT)
        put(ws, r, 7, _dash(costs[i]), MONEY)
        # P7: the channel's own lợi nhuận ròng (đóng góp − QC/AFF of the channel)
        if split or ch.split_unknown:
            put(ws, r, 10, _dash(ch.profit), MONEY)
        else:
            put(
                ws, r, 10,
                f'=IF(AND(ISNUMBER({ov}$B${OV["profit"]}),ISNUMBER(B{r}),ISNUMBER(G{r})),'
                f'IFERROR(B{r}*{margin0}-G{r},"{DASH}"),"{DASH}")',
                MONEY,
            )  # fmt: skip
        has_cost = key != "organic"
        put(
            ws,
            r,
            8,
            f'=IF(ISNUMBER(G{r}),IFERROR(J{r}/G{r},"{DASH}"),"{DASH}")' if has_cost else DASH,
            POINTS,
        )
    # v10 §6.7 rule 2: the overlap line, subtracted, so the channel rows add up to the shop total
    over = data.now.channels.get(OVERLAP)
    if over is not None and over_r is not None:
        put(ws, over_r, 1, OVERLAP_LABEL)
        put(ws, over_r, 2, _dash(None if over.gmv is None else -over.gmv), MONEY)
        put(ws, over_r, 5, _dash(None if over.orders is None else -over.orders), INT)
        if over.gmv is None:
            own_total[2] = data.now.gmv
        if over.orders is None:
            own_total[5] = data.now.orders
        for c in (7, 10):
            put(ws, over_r, c, DASH)
        put(ws, over_r, 4, DASH, PCT)
        put(ws, over_r, 8, DASH, POINTS)
    if split:
        # P7: each channel's cost holds its own Ưu đãi (one combined Chi phí marketing); the row
        # below is what no product owns (ads of no product, other marketing), never dropped
        put(ws, offer_r, 1, REST_LABEL)
        put(ws, offer_r, 2, DASH)
        put(ws, offer_r, 7, _dash(data.now.rest_cost), MONEY)
        put(ws, offer_r, 10, _dash(data.now.rest_profit), MONEY)
    else:
        put(ws, offer_r, 1, "Ưu đãi của shop (thuộc chi phí marketing)")
        put(ws, offer_r, 2, DASH)
        put(ws, offer_r, 7, _dash(data.now.offer_cost), MONEY)
        put(ws, offer_r, 10, f'=IF(ISNUMBER(G{offer_r}),-G{offer_r},"{DASH}")', MONEY)
    put(ws, total_r, 1, "Tổng", bold=True)
    for c, fmt in ((2, MONEY), (5, INT), (7, MONEY), (10, MONEY)):
        L = col(c)
        last = offer_r if c in (7, 10) else offer_r - 1  # the cost and profit rows take the offers
        value = _dash(own_total[c]) if c in own_total else f"=SUM({L}{CH_FIRST}:{L}{last})"
        put(ws, total_r, c, value, fmt, bold=True)
    put(ws, total_r, 4, DASH if differs else _change_vs(f"B{total_r}", prev_total), PCT)
    put(ws, total_r, 8, f"={ov}B{OV['roi']}", POINTS)
    for r in (*range(CH_FIRST, offer_r), total_r):
        put(ws, r, 3, f'=IFERROR(B{r}/B${total_r},"{DASH}")', PCT)
        put(ws, r, 6, f'=IFERROR(B{r}/E{r},"{DASH}")', MONEY)
    for r in (*range(CH_FIRST, offer_r + 1), total_r):
        put(ws, r, 9, f'=IFERROR(G{r}/{ov}$B${OV["gmv"]},"{DASH}")', PCT)
    put(ws, total_r + 2, 1, CH_SPLIT_NOTE if split else CH_NOTE)
    widths(ws, {1: 38}, 14)
    finish(ws, "B4")


# ----------------------------------------------------------------------------- Theo ngày

DAY_HEADER = [
    "Ngày", "GMV Organic", "GMV Quảng cáo", "GMV TTLK", "GMV", "Đơn", COST_LABEL, "Lợi nhuận",
]  # fmt: skip
DAY_FIRST = 4  # first data row


#: the days' channel GMV and the period's differ by float rounding only below this (đ)
DAY_ROUNDING = 0.5


def _days_add_up(data: TongQuanData, key: str) -> bool:
    """The days' ``key`` GMV adds up to the period's figure (the one Theo kênh and the screen
    show). Otherwise the Theo ngày "Tổng" of that channel is a dash: the period figure is unknown,
    a selling day lacks the channel, or the days are not reconciled to it (never a second
    figure for the same window)."""
    period = data.now.channel(key).gmv
    if period is None or any(d.total_gmv and d.gmv.get(key) is None for d in data.days):
        return False
    return abs(sum(d.gmv.get(key) or 0.0 for d in data.days) - period) < DAY_ROUNDING


#: b1202 B3: the Theo ngày row of what the period (Tổng quan / Theo kênh) counts and no day
#: shows: a day's "—" profit or marketing
DAY_REST_LABEL = "Chưa chia theo ngày"
#: D675 (amends D581): the row of the channels' allocation gap. A day keeps its clamp (TTLK kept,
#: Quảng cáo gives way, never a negative cell) while the period is partitioned once, so the days'
#: channels differ from the period split by equal and opposite amounts; this row holds them
DAY_SPLIT_LABEL = "Chênh lệch phân bổ kênh"
DAY_SPLIT_NOTE = "Báo cáo quảng cáo tính đơn theo ngày nhấp; vài ngày vượt GMV của ngày đó"
DAY_NOTE_COL = 9  # beside the row, after the sheet's last column (Lợi nhuận)


def _differences(columns: dict[int, tuple[float | None, list[float | None]]]) -> dict[int, float]:
    """Column -> the period's figure less the days' known ones, where known and different."""
    out: dict[int, float] = {}
    for c, (period, values) in columns.items():
        if period is None:
            continue
        diff = period - sum(v for v in values if v is not None)
        if abs(diff) >= DAY_ROUNDING:
            out[c] = diff
    return out


def _day_channel_gap(data: TongQuanData) -> dict[int, float]:
    """D675: channel column -> the period split less the days' sum. Only when the days hold the
    period's GMV (the row moves GMV between channels, its channels add up to 0); else the days
    are not reconciled and that channel's Tổng stays a dash. A channel the days lack on a selling
    day is no part of it."""
    days = data.days
    out = _differences(
        {
            2 + i: (data.now.channel(key).gmv, [d.gmv.get(key) for d in days])
            for i, key in enumerate(CHANNELS)
            if not any(d.total_gmv and d.gmv.get(key) is None for d in days)
        }
    )
    if out and not _channels_only_move(data, sum(out.values())):
        return {}
    return out


def _day_overlap(data: TongQuanData) -> float | None:
    """The period's overlap line for the Theo ngày sheet: only when the period carries it and the
    days' Quảng cáo plus it are the period's Quảng cáo (else ``None``: the column stays a dash)."""
    over = data.now.channels.get(OVERLAP)
    ads = data.now.channel("ads").gmv
    if over is None or over.gmv is None or ads is None:
        return None
    if any(d.total_gmv and d.gmv.get("ads") is None for d in data.days):
        return None
    days = sum(d.gmv.get("ads") or 0.0 for d in data.days)
    return over.gmv if abs(days + over.gmv - ads) < DAY_ROUNDING else None


def _day_rest(data: TongQuanData) -> dict[int, float]:
    """Column -> the period's Chi phí marketing / Lợi nhuận less the days' known ones, where the
    period's is known and they differ."""
    days = data.days
    return _differences(
        {
            7: (cost_of(data.now), [cost_of_day(d) for d in days]),
            8: (data.now.profit, [d.profit for d in days]),
        }
    )


def _channels_only_move(data: TongQuanData, moved: float) -> bool:
    if data.now.gmv is None:
        return False
    days_gmv = sum(
        d.total_gmv if d.total_gmv is not None else sum(v or 0.0 for v in d.gmv.values())
        for d in data.days
    )
    return abs(data.now.gmv - days_gmv) < DAY_ROUNDING and abs(moved) < DAY_ROUNDING


def cost_of_day(d: DayRow) -> float | None:
    """One day's Chi phí marketing, by the rule of :func:`cost_of`."""
    return _marketing(d.ads_cost, d.aff_cost, d.offer_cost)


def _days(wb: Workbook, data: TongQuanData) -> None:
    ws = wb.create_sheet(SHEET_DAY)
    put(ws, 1, 1, title_of(data)).font = TITLE
    header(ws, 3, DAY_HEADER)
    r = DAY_FIRST - 1
    for r, d in enumerate(data.days, start=DAY_FIRST):
        put(ws, r, 1, d.day, DATE)
        for i, key in enumerate(CHANNELS):
            put(ws, r, 2 + i, _dash(d.gmv.get(key)), MONEY)
        gmv = d.total_gmv if d.total_gmv is not None else f"=SUM(B{r}:D{r})"
        put(ws, r, 5, gmv, MONEY)
        orders = d.total_orders if d.total_orders is not None else _sum(*d.orders.values())
        put(ws, r, 6, _dash(orders), INT)
        put(ws, r, 7, _dash(cost_of_day(d)), MONEY)
        put(ws, r, 8, _dash(d.profit), MONEY)
    partial = {2 + i for i, key in enumerate(CHANNELS) if not _days_add_up(data, key)}
    if any(cost_of_day(d) is None for d in data.days):
        partial.add(7)
    over = _day_overlap(data) if data.days else None
    gap = {} if over is not None or not data.days else _day_channel_gap(data)
    if over is not None:  # v10 §6.7 rule 2: the days (Quảng cáo capped) plus the overlap line
        r += 1  # are the period's Quảng cáo, the platform figure
        put(ws, r, 1, OVERLAP_LABEL)
        put(ws, r, 3, over, MONEY)
        partial.discard(3)
    if gap:  # D675 (a product's file, no overlap line): the days plus this row are the period
        r += 1
        put(ws, r, 1, DAY_SPLIT_LABEL)
        for c, amount in gap.items():
            put(ws, r, c, amount, MONEY)
        put(ws, r, DAY_NOTE_COL, DAY_SPLIT_NOTE)
        partial -= set(gap)
    rest = _day_rest(data) if data.days else {}
    if rest:  # b1202 B3: what the period counts and no day shows, so the Tổng is the period's
        r += 1
        put(ws, r, 1, DAY_REST_LABEL)
        for c, amount in rest.items():
            put(ws, r, c, amount, MONEY)
        partial -= set(rest)
    if data.days and cost_of(data.now) is not None:  # the days (and the rest row) add up to it
        partial.discard(7)
    total = r + 1
    put(ws, total, 1, "Tổng", bold=True)
    # GAP-walk-e4: a column with a "—" day is the period's own figure, never a sum over it
    own = {
        **{2 + i: data.now.channel(k).gmv for i, k in enumerate(CHANNELS)},
        5: data.now.gmv, 6: data.now.orders, 7: cost_of(data.now), 8: data.now.profit,
    }  # fmt: skip
    for c in range(2, 9):
        L = col(c)
        v: float | str = f"=SUM({L}{DAY_FIRST}:{L}{r})" if data.days else DASH  # no rows: no cell
        if c not in partial and data.days and _has_dash(ws, c, DAY_FIRST, r):
            v = _dash(own[c])
        put(ws, total, c, DASH if c in partial else v, INT if c == 6 else MONEY, bold=True)
    widths(ws, {1: 12}, 15)
    finish(ws, "B4")


# ----------------------------------------------------------------------------- Theo sản phẩm

P_HEADER = [
    "Mã SP", "Sản phẩm", "GMV", "Thay đổi", "Lợi nhuận", "% GMV Organic", "% GMV Quảng cáo",
    "% GMV TTLK", ROI_LABEL, "% doanh thu shop", "% lợi nhuận shop", "Chi phí / doanh thu SP",
    f"% {COST_LABEL.lower()} shop", "Nguyên nhân", "Đề xuất",
]  # fmt: skip
P_HEADER_MAIN = P_HEADER[:13]
P_HEADER_ISSUE = P_HEADER[13:]
P_ISSUE_COL = 19
#: hidden helper columns the formulas read: GMV Organic, Quảng cáo, TTLK (they add up to the GMV),
#: Chi phí marketing
P_HELP = ["O", "P", "Q", "R"]
P_HELP_HEADER = ["GMV Organic", "GMV Quảng cáo", "GMV TTLK", COST_LABEL]
P_HELP_COL = 15
P_FIRST = 4


def _product_formulas(ws, r: int, total: int, gmv: float | str | None = None) -> None:
    """GMV = the product's own order GMV when known (``gmv``), else the sum of its channels."""
    put(ws, r, 3, gmv if gmv is not None else f"=SUM(O{r}:Q{r})", MONEY)
    for c, h in ((6, "O"), (7, "P"), (8, "Q")):
        put(ws, r, c, f'=IFERROR({h}{r}/C{r},"{DASH}")', PCT)
    put(ws, r, 9, f'=IFERROR(E{r}/R{r},"{DASH}")', POINTS)
    put(ws, r, 10, f'=IFERROR(C{r}/C${total},"{DASH}")', PCT)
    put(ws, r, 11, f'=IFERROR(E{r}/E${total},"{DASH}")', PCT)
    put(ws, r, 12, f'=IFERROR(R{r}/C{r},"{DASH}")', PCT)
    put(ws, r, 13, f'=IFERROR(R{r}/R${total},"{DASH}")', PCT)


def _product_own_totals(data: TongQuanData) -> dict[int, float | None]:
    """The Theo sản phẩm "Tổng" cells that are the shop's own figure, not the column's sum: a
    column where a row's figure is unknown (its sum would be a part of the shop's). The shop's
    figure is the one Tổng quan / Theo kênh show (``None`` = unknown, a dash). The cancelled-order
    row carries GMV / đơn only: its blank channel, profit and cost cells are not unknown parts."""
    rows = [p.now for p in data.products if p.product_id != CANCELLED_ROW_ID]
    own: dict[int, float | None] = {}
    if any(
        p.now.gmv is None and any(p.now.channel(k).gmv is None for k in CHANNELS)
        for p in data.products
    ):  # the row's GMV is then a sum of its known channels
        own[3] = data.now.gmv
    for c, key in zip((15, 16, 17), CHANNELS, strict=True):
        if data.now.channel(key).gmv is None or any(f.channel(key).gmv is None for f in rows):
            own[c] = data.now.channel(key).gmv
    if any(f.profit is None for f in rows):
        own[5] = data.now.profit
    if any(cost_of(f) is None for f in rows):
        own[18] = cost_of(data.now)
    return own


def _has_dash(ws, c: int, first: int, last: int) -> bool:
    """A cell of column ``c`` in rows ``first``..``last`` shows "—" (an unknown part)."""
    return any(ws.cell(r, c).value == DASH for r in range(first, last + 1))


def _row_gmv(p: ProductRow) -> float | str | None:
    """A product row's GMV cell: its own GMV; ``None`` (the sum of its channels) when only that
    is unknown; "—" when a channel is unknown too, or for "Cả shop" of a period whose cancelled
    total is incomplete (owner Q95): never a sum over unknown parts (GAP-walk-e4)."""
    if p.now.gmv is not None:
        return p.now.gmv
    if p.product_id == SHOP_ROW_LABEL or any(p.now.channel(k).gmv is None for k in CHANNELS):
        return DASH
    return None


def _products(wb: Workbook, data: TongQuanData) -> None:
    ws = wb.create_sheet(SHEET_PRODUCT)
    put(ws, 1, 1, title_of(data)).font = TITLE
    header(ws, 3, P_HEADER_MAIN)
    header(ws, 3, P_HELP_HEADER, P_HELP_COL)
    header(ws, 3, P_HEADER_ISSUE, P_ISSUE_COL)
    total = P_FIRST + len(data.products)
    r = P_FIRST - 1
    for r, p in enumerate(data.products, start=P_FIRST):
        put(ws, r, 1, p.product_id)
        put(ws, r, 2, p.name or (SHOP_ROW_NAME if p.product_id == SHOP_ROW_LABEL else ""))
        prev_gmv = p.prev.gmv if p.prev.gmv is not None else gmv_of(p.prev)
        put(ws, r, 4, _change_vs(f"C{r}", prev_gmv), PCT)
        put(ws, r, 5, _dash(p.now.profit), MONEY)
        for c, key in zip((15, 16, 17), CHANNELS, strict=True):
            put(ws, r, c, _dash(p.now.channel(key).gmv), MONEY)
        put(ws, r, 18, _dash(cost_of(p.now)), MONEY)
        put(ws, r, P_ISSUE_COL, p.cause)
        put(ws, r, P_ISSUE_COL + 1, p.fix)
        _product_formulas(ws, r, total, _row_gmv(p))
    put(ws, total, 1, "Tổng", bold=True)
    own = _product_own_totals(data)
    shop_own = {
        3: data.now.gmv, 5: data.now.profit, 18: cost_of(data.now),
        **{c: data.now.channel(k).gmv for c, k in zip((15, 16, 17), CHANNELS, strict=True)},
    }  # fmt: skip
    for c in (3, 5, 15, 16, 17, 18):  # GAP-walk-e4: a Tổng never sums over a "—" row
        if c not in own and _has_dash(ws, c, P_FIRST, r):
            own[c] = shop_own[c]
    for c in (5, 15, 16, 17, 18):
        L = col(c)
        v = f"=SUM({L}{P_FIRST}:{L}{r})" if data.products else DASH  # no rows: never its own cell
        put(ws, total, c, _dash(own[c]) if c in own else v, MONEY, bold=True)
    prev_gmvs = [p.prev.gmv if p.prev.gmv is not None else gmv_of(p.prev) for p in data.products]
    prev_total = data.prev.gmv if None in prev_gmvs else _sum(*prev_gmvs)
    put(ws, total, 4, _change_vs(f"C{total}", prev_total), PCT)
    gmv_total: float | str | None = f"=SUM(C{P_FIRST}:C{r})" if data.products else DASH
    if 3 in own:
        gmv_total = _dash(own[3])
    _product_formulas(ws, total, total, gmv_total)
    widths(ws, {1: 16, 2: 44, 19: 44, 20: 36}, 15)
    _hide(ws, *P_HELP)
    finish(ws, "C4")


# ----------------------------------------------------------------------------- Theo SKU

SKU_HEADER = [
    "Mã SKU", "Phân loại", "Sản phẩm", "Số lượng bán", "Doanh thu", "Lợi nhuận", "Biên",
    "Tồn kho", "Hệ số combo", "Bán / ngày", "Còn ~ (ngày)",
    f"Cần nhập (= bán/ngày × ({LEAD_DAYS} + {COVER_DAYS}) − tồn kho, tối thiểu 0)",
]  # fmt: skip
SKU_FIRST = 4
#: the row that brings Σ Doanh thu to the period's GMV (returns, lines without a SKU)
SKU_GAP_LABEL = "Chênh lệch: doanh thu dòng đơn khác Doanh số Shopee"
#: AD3 (owner 02/12): the row that brings Σ Lợi nhuận to the shop profit (ads of no product,
#: other marketing, SKUs without a giá vốn); workbook only
SKU_PROFIT_REST_LABEL = (
    "Chênh lệch lợi nhuận: QC không gắn sản phẩm, marketing khác, SKU thiếu giá vốn"
)


def _skus(wb: Workbook, data: TongQuanData) -> None:
    ws = wb.create_sheet(SHEET_SKU)
    put(ws, 1, 1, title_of(data)).font = TITLE
    header(ws, 3, SKU_HEADER)
    r = SKU_FIRST - 1
    for r, k in enumerate(data.skus, start=SKU_FIRST):
        put(ws, r, 1, k.sku)
        put(ws, r, 2, k.variation)
        put(ws, r, 3, k.product_name)
        for c, v, fmt in (
            (4, k.units, INT), (5, k.revenue, MONEY), (6, k.profit, MONEY), (8, k.stock, INT),
            (9, k.combo, INT), (10, k.rate, "#,##0.0"), (11, k.days_left, INT),
        ):  # fmt: skip
            put(ws, r, c, DASH if v is None and c in (8, 10, 11) else v, fmt)
        _sku_formulas(ws, r)
    if data.skus:
        r += 1
        put(ws, r, 1, SKU_GAP_LABEL)
        put(ws, r, 5, f"='{SHEET_OVERVIEW}'!B{OV['gmv']}-SUM(E{SKU_FIRST}:E{r - 1})", MONEY)
        r += 1
        put(ws, r, 1, SKU_PROFIT_REST_LABEL)
        shop = f"'{SHEET_OVERVIEW}'!B{OV['profit']}"
        rest = f"{shop}-SUM(F{SKU_FIRST}:F{r - 2})"
        put(ws, r, 6, f'=IF(ISNUMBER({shop}),{rest},"{DASH}")', MONEY)
    total = r + 1
    put(ws, total, 1, "Tổng", bold=True)
    for c, fmt in ((4, INT), (5, MONEY), (6, MONEY), (8, INT)):
        L = col(c)
        # no rows: the total is "—" (a SUM over its own cell is circular, and missing is not 0)
        put(ws, total, c, f"=SUM({L}{SKU_FIRST}:{L}{r})" if data.skus else DASH, fmt, bold=True)
    if data.skus:
        _sku_formulas(ws, total, need=False)
    else:
        put(ws, total, 7, DASH, PCT)
    widths(ws, {1: 18, 2: 22, 3: 38, 12: 30}, 15)
    finish(ws, "D4")


def _sku_formulas(ws, r: int, need: bool = True) -> None:
    if need:
        put(
            ws,
            r,
            12,
            f'=IF(AND(ISNUMBER(J{r}),ISNUMBER(H{r})),MAX(0,J{r}*({LEAD_DAYS}+{COVER_DAYS})-H{r}),"{DASH}")',
            INT,
        )
    put(ws, r, 7, f'=IF(AND(F{r}<>"",E{r}<>0),F{r}/E{r},"")', PCT)


# ----------------------------------------------------------------------------- Tất cả shop

#: the overview row -> its metric id in the registry (the row is summable when the registry says so)
ROW_METRIC = {
    "gmv": "gmv", "orders": "orders", "profit": "profit", "ads": "cost_ads",
    "aff": "cost_affiliate", "offer": "cost_offers", "cost": "cost_marketing", "aov": "aov",
    "roi": "roi", "margin": "margin", "cost_total": "cost_total",
    "gross": "gross_profit", "contribution": "contribution",
    "margin_gross": "margin_gross", "margin_contribution": "margin_contribution",
}  # fmt: skip
#: ratio rows: never summed or averaged; the Tổng column recomputes them from its own parts
RATIO_ROWS = ("aov", "roi", "margin", "margin_gross", "margin_contribution")
MULTI_FIRST = 4  # first metric row of the all-shops sheet


def summable_row(key: str) -> bool:
    if key == "base":  # the margin's base is a component (a sum), not a metric
        return True
    return key not in RATIO_ROWS and METRICS[ROW_METRIC[key]].summable


def title_multi(datas: list[TongQuanData]) -> str:
    first = datas[0]
    return f"TỔNG QUAN — Tất cả shop · {_d(first.start)}–{_d(first.end)}"


def file_name_multi(datas: list[TongQuanData]) -> str:
    return f"Juli_TongQuan_TatCaShop_{datas[0].start:%d%m%Y}_{datas[0].end:%d%m%Y}.xlsx"


def _multi(wb: Workbook, datas: list[TongQuanData]) -> None:
    """One sheet: a column per shop and a Tổng column. Tổng = the SUM of the shops for a metric the
    registry marks summable, "—" when a shop's figure is unknown; a ratio (AOV, ROI) is recomputed
    from the Tổng parts, never averaged; anything else stays empty (per shop only)."""
    ws = wb.create_sheet(SHEET_OVERVIEW)
    put(ws, 1, 1, title_multi(datas)).font = TITLE
    n = len(datas)
    total_col = 2 + n
    header(ws, 3, ["Chỉ số", *(f"{d.shop_name} ({d.platform})" for d in datas), "Tổng"])
    labels = {
        "gmv": ("GMV (đ)", MONEY), "orders": ("Đơn", INT), "aov": ("AOV (đ)", MONEY),
        "profit": (f"{PROFIT_LABEL} (đ)", MONEY),
        "ads": ("Chi phí quảng cáo (Báo cáo DVHT) (đ)", MONEY),
        "aff": ("Chi phí tiếp thị liên kết (đ)", MONEY), "offer": (OFFER_LABEL, MONEY),
        "cost": (f"{COST_LABEL} (đ)", MONEY),
        "roi": (f"{ROI_LABEL} (lần)", POINTS), "margin": (MARGIN_LABEL, PCT),
        "base": (f"{BASE_LABEL} (đ)", MONEY),
        "cost_total": (f"{COST_TOTAL_LABEL} (đ)", MONEY),
        "gross": (f"{GROSS_LABEL} (đ)", MONEY), "margin_gross": (MARGIN_GROSS_LABEL, PCT),
        "contribution": (f"{CONTRIBUTION_LABEL} (đ)", MONEY),
        "margin_contribution": (MARGIN_CONTRIBUTION_LABEL, PCT),
    }  # fmt: skip
    values = [_overview_values(d.now) for d in datas]
    row = {k: OV[k] for k in OV}  # the single-shop layout: same rows
    for key, (label, fmt) in labels.items():
        r = row[key]
        put(ws, r, 1, label)
        for j in range(n):
            L = col(2 + j)
            if key == "aov":
                v: object = f'=IFERROR({L}{row["gmv"]}/{L}{row["orders"]},"")'
            elif key == "cost":
                parts = f"=SUM({L}{row['ads']}:{L}{row['offer']})"
                v = DASH if values[j][key] is None else parts
            elif key == "roi":
                v = f'=IFERROR({L}{row["profit"]}/{L}{row["cost_total"]},"")'
            elif key == "margin":
                v = f'=IFERROR({L}{row["profit"]}/{L}{row["base"]},"")'
            elif key in ("margin_gross", "margin_contribution"):
                src = row["gross" if key == "margin_gross" else "contribution"]
                v = f'=IFERROR({L}{src}/{L}{row["base"]},"")'
            else:
                v = _dash(values[j][key])  # a blank would read as 0 in the ratios below
            put(ws, r, 2 + j, v, fmt)
        T, first, last = col(total_col), col(2), col(1 + n)
        if key == "aov":
            total: object = f'=IFERROR({T}{row["gmv"]}/{T}{row["orders"]},"")'
        elif key == "roi":
            total = f'=IFERROR({T}{row["profit"]}/{T}{row["cost_total"]},"")'
        elif key == "margin":
            total = f'=IFERROR({T}{row["profit"]}/{T}{row["base"]},"")'
        elif key in ("margin_gross", "margin_contribution"):
            src = row["gross" if key == "margin_gross" else "contribution"]
            total = f'=IFERROR({T}{src}/{T}{row["base"]},"")'
        elif summable_row(key):  # a SUM skips a shop's "—": the total of the rest is no total
            unknown = any(v[key] is None for v in values)
            total = DASH if unknown else f"=SUM({first}{r}:{last}{r})"
        else:
            total = None
        put(ws, r, total_col, total, fmt, bold=True)
    # GMV by channel: summable like the GMV it splits
    for i, key in enumerate(CHANNELS):
        r = OV["base"] + 1 + i
        put(ws, r, 1, f"GMV {CHANNEL_LABELS[key]} (đ)")
        for j, d in enumerate(datas):
            put(ws, r, 2 + j, _dash(d.now.channel(key).gmv), MONEY)
        partial = any(d.now.channel(key).gmv is None and not d.no_ads for d in datas)
        whole = f"=SUM({col(2)}{r}:{col(1 + n)}{r})"
        put(ws, r, total_col, DASH if partial else whole, MONEY, bold=True)
    widths(ws, {1: 40}, 20)
    finish(ws, "B4")


def build_multi(datas: list[TongQuanData]) -> Workbook:
    wb = new_workbook()
    _multi(wb, datas)
    notes_sheet.notes_sheet(wb)
    for ws in wb.worksheets:
        for r in ws.iter_rows():
            for c in r:
                if c.font is None or c.font.name != "Arial":
                    c.font = FONT
    return wb


def build_multi_bytes(datas: list[TongQuanData]) -> bytes:
    return save_bytes(build_multi(datas))


def build(data: TongQuanData) -> Workbook:
    wb = new_workbook()
    _overview(wb, data)
    if data.bridge is not None:
        _profit(wb, data, data.bridge)
    _channels(wb, data)
    _days(wb, data)
    _products(wb, data)
    _skus(wb, data)
    title = title_of(data)
    rs.months_sheet(wb, title, data.months)
    rs.koc_sheet(wb, title, data.koc, data.affiliate_share or rs.AffiliateShare())
    rs.analysis_sheet(wb, title, data.analysis)
    notes_sheet.notes_sheet(wb)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if c.font is None or c.font.name != "Arial":
                    c.font = FONT
    return wb


def build_bytes(data: TongQuanData) -> bytes:
    return save_bytes(build(data))
