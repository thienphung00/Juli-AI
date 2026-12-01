"""Shared constants, the typed refusal and small helpers of the per-family translations."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from juli_backend.services.shopee_analytics import forecast_base
from juli_backend.services.shopee_builder.engine.contract import Band, OptionInput
from juli_backend.services.shopee_recommendations import kinds as reco_kinds

#: Cashback / coupon affiliates (ADR-122 d.9): matched on the lower-cased handle, whole word or
#: prefix. They get ``extra_share`` 0, are labelled below and are never suggested samples.
CASHBACK_AFFILIATES: tuple[str, ...] = ("accesstradevn", "shopbackvn_", "shopback", "accesstrade")
CASHBACK_LABEL = "trang hoàn tiền / mã giảm giá"

#: Ads / affiliate notes (Vietnamese, shown on the card).
NOTE_ADS_NOT_ESTIMABLE = "cần chạy thử"
#: new ads (F1 / F2 / F4, owner #281-#283): the note that blocks orders, GMV and profit
NOTE_ADS_NO_HISTORY = "Chưa có lịch sử quảng cáo để đo giá hiển thị và CTR."
NOTE_ADS_FEW_ORDERS = (
    f"Sản phẩm chưa đủ {forecast_base.MIN_EVENTS} đơn trong {forecast_base.WINDOWS[-1]} ngày."
)
NOTE_ADS_NO_CLICKS = "Sản phẩm chưa có lượt nhấp theo ngày để tính tỉ lệ chuyển đổi."
NOTE_ADS_CONVERSION_OVER = "Đơn nhiều hơn lượt nhấp nên chưa tính được tỉ lệ chuyển đổi."
NOTE_ADS_SPEND_UNKNOWN = "Chưa biết chi phí quảng cáo hiện tại của sản phẩm."
NOTE_NO_GAIN = "Không thêm từ khoá nào so với hiện tại: không dự kiến thêm lượt xem hay đơn."
NOTE_NOT_MEASURED = NOTE_ADS_NOT_ESTIMABLE  # F5: title / cover, until measured
NOTE_KOL_NOT_ESTIMABLE = "đo sau lần gửi mẫu đầu"
NOTE_NO_PACK_EVIDENCE = "chưa có dữ liệu cho quy cách này"
#: Deal Sốc (Mua kèm / Quà tặng): the attach rate is read off the main product's own order lines, so
#: it needs far fewer events than a funnel metric (``forecast_base.MIN_EVENTS``)
MIN_ATTACH_ORDERS = 10
NOTE_ATTACH_FEW_ORDERS = f"Chưa đủ {MIN_ATTACH_ORDERS} đơn của sản phẩm chính."
NOTE_FOLLOWER = "chưa biết tỉ lệ người theo dõi"
#: P100-C (B.10): too few orders to measure who moves up to a tier -> cost and break-even only
NOTE_COMBO_REACH = "chưa đủ đơn để đo số đơn lên mức combo"
NOTE_COMBO_NO_HISTORY = "shop chưa chạy combo, chưa đo được số đơn sẽ mua thêm để lên mức combo"
#: Phân loại / set: no new variation is cheaper per unit than buying single units
NOTE_SET_NOT_CHEAPER = "chưa có set nào rẻ hơn mua lẻ"
NOTE_PACK_SOLD = "Shop đang bán quy cách này: khách chuyển sang listing mới, không thêm đơn."

#: Priors tagged "prior" (ước tính chung) until the shop's own results calibrate them (ADR-121).
#: A visible discount / badge converts a few more clicks: relative CTOR lift at P10 / P50 / P90.
CTOR_VISIBLE_OFFER = (Decimal("0"), Decimal("0.01"), Decimal("0.03"))
#: Share of the orders that sit under a minimum / one unit under a tier that move up to it: the
#: prior (ADR-122 d.13 E2), used only when the scope has too few orders to measure it. Owner
#: #116: a voucher's rho (share of the near orders that upgrade) at P10 / P50 / P90 -- P50 20 %,
#: always this prior until calibrated.
REACH = (Decimal("0"), Decimal("0.2"), Decimal("0.5"))
#: E2: an order within this share below a voucher minimum / combo tier today reaches it.
REACH_WINDOW = Decimal("0.2")
#: E2: fewer orders than this in the scope -> the reach is the tagged prior, not measured.
MIN_REACH_ORDERS = 30
#: Owner #116: the shop's voucher take-up (share of qualifying orders that use a shop voucher) is
#: measured once per shop when at least this many orders in the window carried one: its relative
#: standard error is about sqrt((1 - u) / k), ~17 % at k = 20 and u = 0,4 -- fewer, and one order
#: moves it by 5 points. Below it, the labelled prior.
TAKEUP_MIN_VOUCHER_ORDERS = 20
#: Owner #116: the take-up prior (basis "prior") until the shop has enough voucher orders; never 1
#: (not every qualifying buyer collects and applies a code). 40 %: the take-up measured on the one
#: real shop checked (26/11), until pooled shops calibrate it.
TAKEUP_PRIOR = Decimal("0.4")
#: The second driver of a two-driver listing / basket family earns this share of the lead
#: driver's predicted lift (tagged "prior").
CO_DRIVER_SHARE = Decimal("0.5")
#: Minimum days with and without ads (and before / after a KOL) before an extra share is measured.
MIN_MEASURE_DAYS = 5
#: Z of the P90 of a normal (the engine fits through P10 / P50 / P90).
Z90 = Decimal("1.2815515655")
#: A flash sale / a day count never goes below one day.
HOURS_PER_DAY = 24


class FamilyRefused(ValueError):
    """The version cannot become an option; ``code`` is stable."""

    def __init__(self, code: str, text: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.text = text


def dec(value: object) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def point(x: Decimal) -> Band:
    return Band(x, x, x)


def band3(t: tuple[Decimal, Decimal, Decimal]) -> Band:
    return Band(*t)


def scaled(b: Band, k: Decimal) -> Band:
    """A band times a factor, kept ordered (a negative factor swaps the ends)."""
    a, m, c = b.p10 * k, b.p50 * k, b.p90 * k
    return Band(min(a, c), m, max(a, c))


def clamp01(x: Decimal) -> Decimal:
    return min(max(x, Decimal(0)), Decimal(1))


#: Kinds whose prior reaches the engine as a hard-coded band (not through ``predict_lift``, which
#: floors at the source): the floor is applied to them in :func:`floor_prior_drivers`. The
#: size-scaled lifts of the other kinds (price, listing, ...) are floored before they are scaled.
FLOOR_AT_RUN: tuple[str, ...] = ("min_spend_voucher", "bundle_deal")
#: The card target metric -> the builder driver that carries it ("orders" move through CTOR).
_DRIVER_OF_TARGET = {"views": "views", "ctr": "ctr", "ctor": "ctor", "orders": "ctor", "aov": "aov"}


def floor_prior_drivers(option: OptionInput) -> OptionInput:
    """Owner rule 2026-11-15: the driver that carries the kind's uplift, when it is a generic
    prior, is at least ``MIN_PRIOR_LIFT`` at P50 (same helper as the card). Measured / shop /
    product-history / not_estimable drivers and exempt kinds are returned as they are."""
    if option.kind not in FLOOR_AT_RUN or option.kind not in reco_kinds.KINDS:
        return option
    lead = _DRIVER_OF_TARGET.get(reco_kinds.spec(option.kind).target_metric)
    drivers = []
    for d in option.drivers:
        # owner #116: an upgrade-driven AOV lift is the upgraders' own spend (one draw with
        # their uses): never floored, else GMV and the voucher's uses would disagree
        if d.metric == lead and d.basis == "prior" and d.lift is not None and d.upgrade_of is None:
            lift = Band(
                *reco_kinds.floor_prior_band(option.kind, d.lift.p10, d.lift.p50, d.lift.p90)
            )
            d = replace(d, lift=lift)
        drivers.append(d)
    return replace(option, drivers=tuple(drivers))
