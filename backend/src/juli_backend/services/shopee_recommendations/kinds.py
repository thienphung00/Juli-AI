"""The vocabulary of a recommendation card: families, change kinds and what each one means.

Contract section 12 (families) and section 8 (critical metric -> allowed kinds). One
:class:`KindSpec` per ``change_kind`` says which family it belongs to, which metric it is
predicted to move, which ADR-118 proposal kind / read-back kind / simulation kind it maps to,
and which Seller Centre page carries it (assisted execution, p90-plan "Assisted execution").

Nothing here computes a number.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from juli_backend.services.metrics.capabilities import SECTION8

FAMILIES: tuple[str, ...] = (
    "ads",
    "promotion",
    "voucher",
    "sale",
    "combo",
    "affiliate",
    "listing",
    "mega_sale",
)
FAMILY_LABELS: dict[str, str] = {
    "ads": "Dịch vụ hiển thị",
    "promotion": "Khuyến mãi / giá",
    "voucher": "Mã Giảm Giá",
    "sale": "Flash Sale Của Shop",
    "combo": "Combo Khuyến Mãi",
    "affiliate": "Tiếp thị liên kết",
    "listing": "Tên, từ khoá, ảnh bìa",
    "mega_sale": "Chiến dịch lớn (mega sale)",
}

#: Target metrics a lift is predicted on. ``ads_gmv`` = direct revenue of the ad (placed
#: orders, labelled so); ``none`` = no volume effect is predicted (the certain layer alone).
METRICS: tuple[str, ...] = ("views", "ctr", "ctor", "aov", "orders", "ads_gmv", "roas", "none")


@dataclass(frozen=True)
class Page:
    """Where in Seller Centre the change is made (a person clicks Shopee's own Save)."""

    label: str
    path: str | None  # ``/portal/...`` as recon-verified; None = not verified yet
    verified: bool = True
    #: One item's own page, ``{item_id}`` filled in (p91 D-13). The shape is from the seller's
    #: own address bar, not yet recon-verified: the sheet flags it and falls back to ``path``.
    item_path: str | None = None


@dataclass(frozen=True)
class Slider:
    """One what-if input the seller can move. ``default`` is the generator's choice; the
    acceptance statistics may move it (never an effect estimate)."""

    key: str
    label: str
    unit: str  # "vnd" | "pct" | "count" | "days" | "roas"
    minimum: float
    maximum: float
    step: float


@dataclass(frozen=True)
class KindSpec:
    key: str
    family: str
    label: str
    proposal_kind: str  # shop_proposals.KINDS
    subject_type: str  # item | shop | campaign
    target_metric: str
    page: Page
    #: ``card_events.verification`` change kind, None when no reader exists yet.
    verify_kind: str | None = None
    #: ``juli-sim/priors/v1`` change kind, None when the simulation does not cover it.
    sim_kind: str | None = None
    #: (P10, P90) relative lift on ``target_metric`` for a "medium" gap.
    prior: tuple[float, float] = (0.02, 0.10)
    #: True: the prior is per 1 % price change (price levers), not a flat range.
    price_scaled: bool = False
    sliders: tuple[Slider, ...] = field(default=())


_ADS = Page("Marketing › Quảng cáo Shopee", "/portal/marketing/pas/index")
_VOUCHER = Page("Marketing › Voucher của tôi", "/portal/marketing/vouchers/list")
_DISCOUNT = Page("Marketing › Chương trình giảm giá", "/portal/marketing/list/discount")
_FLASH = Page("Marketing › Flash Sale của shop", "/portal/marketing/shop-flash-sale/list")
_AFFILIATE = Page("Tiếp thị liên kết", "/portal/web-seller-affiliate/homepage")
_PRODUCT = Page("Sản phẩm › Tất cả sản phẩm", "/portal/product/list/all")
#: The product edit page (title, description, variations, status) -- p91 D-13.
_EDIT = Page(
    "Sản phẩm › Sửa sản phẩm",
    "/portal/product/list/all",
    item_path="/portal/product/{item_id}",
)
_COMBO = Page("Marketing › Combo khuyến mãi", "/portal/marketing/bundle/new")
#: The price lives on the product's own edit page (the Connector opens the same address).
_PRICE_EDIT = Page(
    "Sản phẩm › Sửa sản phẩm",
    "/portal/product/list/all",
    item_path="/portal/product/{item_id}",
)
_ADD_ON = Page("Marketing › Mua kèm deal sốc", "/portal/marketing/add-on-deal/create")
#: Thêm sản phẩm (a new listing): the form is not recorded yet, so no fill (P97 D85.16)
_NEW_LISTING = Page("Sản phẩm › Thêm sản phẩm", "/portal/product/new", verified=False)
_PROGRAMME = Page("Marketing › Chương trình của Shopee", None, verified=False)
#: Keyword roles are Juli's own key list (ADR-120 d.11), kept in Juli Ops, not in Seller Centre.
_JULI_KEYWORDS = Page("Juli › Từ khoá của sản phẩm", None, verified=False)

#: S7: the sub-label of a Mã Giảm Giá card (the voucher kinds share Shopee's name) by its scope.
VOUCHER_SCOPE_LABELS: dict[str, str] = {
    "shop": "Voucher toàn Shop",
    "product": "Voucher sản phẩm",
}
VOUCHER_KINDS: tuple[str, ...] = ("min_spend_voucher", "review_voucher")
VOUCHER_NAME = "Mã Giảm Giá"
#: kind -> the minimum-spend part of its name; the card title reads
#: "Mã Giảm Giá · <scope> · <part>", e.g. "Mã Giảm Giá · Voucher sản phẩm · không đơn tối thiểu".
VOUCHER_MIN_PARTS: dict[str, str] = {
    "min_spend_voucher": "đơn tối thiểu",
    "review_voucher": "không đơn tối thiểu",
}


def voucher_scope_label(scope: str | None) -> str:
    return VOUCHER_SCOPE_LABELS["product" if scope == "product" else "shop"]


def voucher_title(kind: str, scope: str | None, min_spend: float | None = None) -> str:
    """The head of a Mã Giảm Giá card's title (S7), the one rule every card path uses: Shopee's
    name, the scope, then the minimum-spend part of the kind. A ``min_spend_voucher`` whose own
    minimum is 0 (the builder saves every voucher as that kind) reads "không đơn tối thiểu"."""
    part = VOUCHER_MIN_PARTS[kind]
    if kind == "min_spend_voucher" and min_spend is not None and float(min_spend) <= 0:
        part = VOUCHER_MIN_PARTS["review_voucher"]
    return f"{VOUCHER_NAME} · {voucher_scope_label(scope)} · {part}"


_S = Slider
KINDS: dict[str, KindSpec] = {
    # ---- ads
    "ads_budget": KindSpec(
        "ads_budget",
        "ads",
        "Đổi ngân sách ngày",
        "ads",
        "campaign",
        "ads_gmv",
        _ADS,
        verify_kind="daily_budget",
        prior=(0.03, 0.25),
        sliders=(_S("daily_budget", "Ngân sách / ngày", "vnd", 0, 100_000_000, 10_000),),
    ),
    "ads_roas_target": KindSpec(
        "ads_roas_target",
        "ads",
        "Đổi Mục tiêu ROAS",
        "ads",
        "campaign",
        "roas",
        _ADS,
        verify_kind="roas_target",
        prior=(0.02, 0.15),
        sliders=(_S("roas_target", "Mục tiêu ROAS", "roas", 1, 50, 0.1),),
    ),
    "ads_purpose": KindSpec(
        "ads_purpose",
        "ads",
        "Đặt mục đích chiến dịch",
        "ads",
        "campaign",
        "none",
        _ADS,
        prior=(0, 0),
    ),
    "ads_pause": KindSpec(
        "ads_pause",
        "ads",
        "Tạm dừng chiến dịch",
        "ads",
        "campaign",
        "ads_gmv",
        _ADS,
        prior=(-0.9, -0.4),
    ),
    # P92 B-4: keywords + bids of a manual keyword campaign. No certain layer and no preset prior:
    # the card shows the keywords, their volumes and the shop's own report, never an invented lift.
    "ads_keywords": KindSpec(
        "ads_keywords",
        "ads",
        "Từ khoá và giá thầu quảng cáo",
        "ads",
        "campaign",
        "none",
        _ADS,
        prior=(0, 0),
    ),
    # P99: a NEW Hiển thị Sản phẩm campaign (the builder's Ads tab). Its certain layer is the
    # spend; no preset prior: extra orders are measured on / off days only (ADR-122 d.8).
    "ads_new_campaign": KindSpec(
        "ads_new_campaign",
        "ads",
        "Chiến dịch quảng cáo mới",
        "ads",
        "item",
        "none",
        _ADS,
        prior=(0, 0),
    ),
    "ads_add_product": KindSpec(
        "ads_add_product",
        "ads",
        "Thêm sản phẩm vào chiến dịch nhóm",
        "ads",
        "item",
        "ads_gmv",
        _ADS,
        prior=(0.02, 0.15),
    ),
    "ads_remove_product": KindSpec(
        "ads_remove_product",
        "ads",
        "Gỡ sản phẩm khỏi chiến dịch nhóm",
        "ads",
        "item",
        "ads_gmv",
        _ADS,
        prior=(-0.9, -0.4),
    ),
    # ---- promotion
    "product_discount": KindSpec(
        "product_discount",
        "promotion",
        "Chương Trình Của Shop",
        "price",
        "item",
        "ctor",
        _DISCOUNT,
        verify_kind="price",
        sim_kind="product_discount",
        price_scaled=True,
        sliders=(_S("discount_pct", "Mức giảm", "pct", 0, 60, 1),),
    ),
    "price": KindSpec(
        "price",
        "promotion",
        "Giá",
        "price",
        "item",
        "ctor",
        _PRICE_EDIT,
        verify_kind="price",
        sim_kind="product_discount",
        price_scaled=True,
        sliders=(_S("new_price_pct", "Giá mới so với giá hiện tại", "pct", 50, 150, 1),),
    ),
    # ---- voucher
    "min_spend_voucher": KindSpec(
        "min_spend_voucher",
        "voucher",
        "Mã Giảm Giá · đơn tối thiểu",
        "voucher",
        "shop",
        "aov",
        _VOUCHER,
        verify_kind="voucher",
        sim_kind="voucher_min_spend",
        prior=(0.03, 0.12),
        sliders=(
            _S("value", "Giá trị voucher", "vnd", 1_000, 500_000, 1_000),
            _S("max_value", "Mức giảm tối đa", "vnd", 1_000, 500_000, 1_000),
            _S("min_spend", "Giá trị đơn hàng tối thiểu", "vnd", 0, 5_000_000, 10_000),
            _S("quantity", "Số lượng voucher", "count", 1, 100_000, 1),
            _S("days", "Số ngày", "days", 1, 90, 1),
        ),
    ),
    "review_voucher": KindSpec(
        "review_voucher",
        "voucher",
        "Mã Giảm Giá · không đơn tối thiểu",
        "voucher",
        "shop",
        "ctor",
        _VOUCHER,
        verify_kind="voucher",
        sim_kind="voucher_min_spend",
        prior=(0.01, 0.06),
        sliders=(
            _S("value", "Giá trị voucher", "vnd", 1_000, 500_000, 1_000),
            _S("min_spend", "Giá trị đơn hàng tối thiểu", "vnd", 0, 5_000_000, 10_000),
            _S("quantity", "Số lượng voucher", "count", 1, 100_000, 1),
            _S("days", "Số ngày", "days", 1, 90, 1),
        ),
    ),
    "voucher_cap": KindSpec(
        "voucher_cap",
        "voucher",
        "Giảm giá trị / mức tối đa voucher",
        "voucher",
        "shop",
        "ctor",
        _VOUCHER,
        verify_kind="voucher",
        sim_kind="voucher_min_spend",
        prior=(-0.05, 0.0),
        sliders=(
            _S("value", "Giá trị voucher", "vnd", 1_000, 500_000, 1_000),
            _S("quantity", "Số lượng voucher", "count", 1, 100_000, 1),
        ),
    ),
    # ---- sale
    "flash_sale": KindSpec(
        "flash_sale",
        "sale",
        "Flash Sale Của Shop",
        "flash_sale",
        "item",
        "orders",
        _FLASH,
        sim_kind="flash_sale",
        price_scaled=True,
        sliders=(
            _S("discount_pct", "Mức giảm", "pct", 0, 70, 1),
            _S("units", "Số lượng suất", "count", 1, 100_000, 1),
        ),
    ),
    "program_registration": KindSpec(
        "program_registration",
        "sale",
        "Đăng ký chương trình Shopee",
        "program",
        "item",
        "orders",
        _PROGRAMME,
        price_scaled=True,
        sliders=(
            _S("discount_pct", "Mức giảm", "pct", 0, 70, 1),
            _S("units", "Số lượng", "count", 1, 100_000, 1),
        ),
    ),
    # ---- combo
    "bundle_deal": KindSpec(
        "bundle_deal",
        "combo",
        "Combo Khuyến Mãi",
        "bundle",
        "item",
        "aov",
        _COMBO,
        sim_kind="combo_pack",
        prior=(0.03, 0.12),
        sliders=(
            _S("tier2_pct", "Giảm khi mua 2", "pct", 0, 50, 1),
            _S("tier3_pct", "Giảm khi mua 3", "pct", 0, 60, 1),
        ),
    ),
    "add_on": KindSpec(
        "add_on",
        "combo",
        "Mua Kèm Deal Sốc",
        "bundle",
        "item",
        "aov",
        _ADD_ON,
        sim_kind="combo_pack",
        prior=(0.02, 0.08),
        sliders=(_S("addon_discount_pct", "Giảm cho món mua kèm", "pct", 0, 60, 1),),
    ),
    "gift": KindSpec(
        "gift",
        "combo",
        "Mua Để Nhận Quà",
        "bundle",
        "item",
        "ctor",
        _ADD_ON,
        sim_kind="combo_pack",
        prior=(0.01, 0.06),
        sliders=(_S("min_spend", "Điều kiện nhận quà", "vnd", 0, 5_000_000, 10_000),),
    ),
    "variation_set": KindSpec(
        "variation_set",
        "combo",
        "Phân loại hàng",
        "bundle",
        "item",
        "aov",
        _PRODUCT,
        sim_kind="combo_pack",
        prior=(0.03, 0.10),
        sliders=(_S("set_size", "Số món / bộ", "count", 2, 12, 1),),
    ),
    # ---- affiliate
    "affiliate_commission": KindSpec(
        "affiliate_commission",
        "affiliate",
        "Đổi hoa hồng chiến dịch mở rộng",
        "other",
        "item",
        "views",
        _AFFILIATE,
        prior=(0.03, 0.20),
        sliders=(_S("commission_pct", "Hoa hồng", "pct", 0, 50, 0.5),),
    ),
    "affiliate_target_campaign": KindSpec(
        "affiliate_target_campaign",
        "affiliate",
        "Chiến dịch liên kết chỉ định (KOL)",
        "other",
        "item",
        "views",
        _AFFILIATE,
        prior=(0.02, 0.15),
        sliders=(_S("commission_pct", "Hoa hồng", "pct", 0, 50, 0.5),),
    ),
    # ---- P91 D-9 KOL cards (``kol_cards``): one creator, one pitched product
    "affiliate_sample": KindSpec(
        "affiliate_sample",
        "affiliate",
        "Gửi mẫu cho KOL",
        "other",
        "item",
        "orders",
        _AFFILIATE,
        prior=(0.0, 0.0),
        sliders=(
            _S("qty", "Số lượng mẫu", "count", 1, 50, 1),
            _S("commission_pct", "Hoa hồng cho KOL", "pct", 0, 50, 0.5),
        ),
    ),
    "affiliate_invite": KindSpec(
        "affiliate_invite",
        "affiliate",
        "Mời KOL",
        "other",
        "item",
        "orders",
        _AFFILIATE,
        prior=(0.0, 0.0),
        sliders=(_S("commission_pct", "Hoa hồng cho KOL", "pct", 0, 50, 0.5),),
    ),
    # ---- listing (traffic levers: no certain layer, a predicted range only)
    "title": KindSpec(
        "title",
        "listing",
        "Tên sản phẩm",
        "title",
        "item",
        "views",
        _EDIT,
        verify_kind="title",
        prior=(0.03, 0.15),
    ),
    "keyword": KindSpec(
        "keyword",
        "listing",
        "Đổi từ khoá Chính",
        "other",
        "item",
        "views",
        _JULI_KEYWORDS,
        prior=(0.02, 0.10),
    ),
    "cover_image": KindSpec(
        "cover_image",
        "listing",
        "Ảnh bìa",
        "images",
        "item",
        "ctr",
        _EDIT,
        verify_kind="images",
        prior=(0.02, 0.12),
    ),
    "price_display": KindSpec(
        "price_display",
        "listing",
        "Ghi đơn giá trên ảnh bìa",
        "images",
        "item",
        "ctr",
        _PRODUCT,
        verify_kind="images",
        prior=(0.01, 0.06),
    ),
    # ---- listing, p91 D-13 (planned by hand or imported): no certain layer; a predicted range
    # only where a prior exists, otherwise "không ước tính"
    "description_first_line": KindSpec(
        "description_first_line",
        "listing",
        "Mô tả sản phẩm",
        "other",
        "item",
        "ctor",
        _EDIT,
        verify_kind="description_first_line",
        prior=(0.0, 0.04),
    ),
    "variation_restructure": KindSpec(
        "variation_restructure",
        "listing",
        "Gom lại phân loại",
        "other",
        "item",
        "none",
        _EDIT,
        verify_kind="variations",
        prior=(0, 0),
    ),
    "listing_hide": KindSpec(
        "listing_hide",
        "listing",
        "Ẩn sản phẩm (không xoá)",
        "other",
        "item",
        "none",
        _EDIT,
        verify_kind="listing_status",
        prior=(0, 0),
    ),
    "listing_relist": KindSpec(
        "listing_relist",
        "listing",
        "Đưa sản phẩm trở lại (nhập hàng)",
        "other",
        "item",
        "none",
        _EDIT,
        verify_kind="listing_status",
        prior=(0, 0),
    ),
    # ---- mega sale (composite)
    "mega_sale": KindSpec(
        "mega_sale",
        "mega_sale",
        "Chiến dịch lớn (nhiều thay đổi, một ngân sách)",
        "program",
        "shop",
        "orders",
        _PROGRAMME,
        prior=(0.05, 0.30),
        sliders=(_S("budget_cap_per_day", "Trần chi / ngày", "vnd", 0, 1_000_000_000, 10_000),),
    ),
    # P97 D85.16: a new listing that sells existing products together (``listing_combo.py``)
    "listing_combo": KindSpec(
        "listing_combo",
        "combo",
        "Listing combo mới",
        "other",
        "item",
        "aov",
        _NEW_LISTING,
        prior=(0.0, 0.0),
    ),
    # p91 D-3: a combo of 2-3 different products (calculator in ``combo.py``)
    "combo_multi": KindSpec(
        "combo_multi",
        "combo",
        "Combo Khuyến Mãi",
        "bundle",
        "item",
        "aov",
        _COMBO,
        sim_kind="combo_pack",
        prior=(0.03, 0.12),
    ),
}

#: Contract section 8. Keyed by the critical metric (``services/shopee_analytics/critical.py``
#: ``CHANGE_KINDS``); the generators emit only kinds the metric allows, and the card carries
#: the key it came from. Section 8 is part of the capability table (owner #115,
#: ``metrics.capabilities.SECTION8``): every kind wired to a metric moves it there, and a kind or
#: a metric without a row fails ``tests/unit/test_metric_capabilities.py``.
WIRING: Mapping[str, tuple[str, ...]] = SECTION8


#: D375: how each kind is written, ONE place. Shopee has no API write: every Shopee card is a
#: Connector fill (or the same Seller Centre page done by hand + "Đã làm"). A kind is
#: ``connector_native`` only when a Seller Centre capture shows its form takes a future start
#: time; without one it is ``connector_non_native`` and its fill job is held until the planned
#: start (VN). D413 capture
#: ``private/archive/fasttrack-notes/batch-9/captures/sc-native-schedule-2026-12-10.md``
#: (read only, 10/12/2026): these kinds' forms keep a future start and list it as upcoming.
#: Stay non-native: program_registration / mega_sale (Shopee sets the window), affiliate_sample
#: (partial), every ads edit kind, affiliate_commission and every listing kind. A native kind's
#: fill payload MUST start at the card's planned start (``fill_queue.retime_for_planned_start``).
NATIVE_SCHEDULE_KINDS: frozenset[str] = frozenset(
    {
        "product_discount",
        "bundle_deal",
        "add_on",
        "gift",
        "flash_sale",
        "min_spend_voucher",
        "review_voucher",
        "voucher_cap",
        "ads_new_campaign",
        "affiliate_target_campaign",
        "affiliate_invite",
    }
)
WRITE_METHOD_NATIVE = "connector_native"
WRITE_METHOD_NON_NATIVE = "connector_non_native"


def write_method(kind: str) -> str:
    """``connector_native`` | ``connector_non_native`` (``shop_proposals.lifecycle``)."""
    return WRITE_METHOD_NATIVE if kind in NATIVE_SCHEDULE_KINDS else WRITE_METHOD_NON_NATIVE


WRITE_METHODS: Mapping[str, str] = {k: write_method(k) for k in KINDS}


def spec(kind: str) -> KindSpec:
    try:
        return KINDS[kind]
    except KeyError:
        raise ValueError(f"unknown change_kind {kind!r}") from None


def kind_label(kind: str, fallback: str | None = None) -> str | None:
    """The kind's own name ("Mua Kèm Deal Sốc"), never its family's ("Combo Khuyến Mãi")."""
    found = KINDS.get(kind)
    return found.label if found else fallback


def allowed_for_metric(metric: str) -> tuple[str, ...]:
    """Section 8: the kinds a critical metric may be answered with."""
    return WIRING.get(metric, ())


def kinds_of(family: str) -> tuple[str, ...]:
    return tuple(k for k, s in KINDS.items() if s.family == family)


#: Listing changes that are planned by hand and imported from a file (p91 D-13), in the order of
#: the import sheet's "loại thay đổi" list. ``title`` and ``cover_image`` are older kinds.
PLANNED_LISTING_KINDS: tuple[str, ...] = (
    "title",
    "description_first_line",
    "cover_image",
    "variation_restructure",
    "listing_hide",
    "listing_relist",
)


# ----------------------------------------------------------------------------- prior floor

#: Owner rule 2026-11-15: a generic-prior uplift is at least 5 % ("generic uplift is a fall back";
#: measured, calibrated or own-price-response lifts are used as they are). One value for the card
#: engine (``prediction.predict_lift``) and the Tự tạo builder (``engine_families``).
MIN_PRIOR_LIFT = Decimal("0.05")

#: Kinds whose prior is never floored, each with the reason. A prior whose P50 is <= 0 is
#: exempt as well (:func:`floor_prior_band`), whatever its kind.
FLOOR_EXEMPT: dict[str, str] = {
    "ads_pause": "removal action: the designed effect is a loss of ad revenue",
    "ads_roas_target": (
        "prior is on ROAS, not volume; a raise is already above 5 %, "
        "a lowering lowers ROAS by design"
    ),
    "ads_remove_product": "removal action: the designed effect is a loss of ad revenue",
    "ads_purpose": "no volume effect is predicted (target metric none)",
    "ads_keywords": "no preset prior: the card shows keywords and the shop's own report",
    "ads_new_campaign": "no preset prior: extra orders are measured on / off days only",
    "voucher_cap": "limit action: the designed effect is zero or negative",
    "review_voucher": "designed effect is small (a thank-you voucher, no minimum spend)",
    "listing_hide": "removal action: hiding takes the listing's views away",
    "listing_relist": "no preset prior: measured after the relist",
    "variation_restructure": "no preset prior: the effect is a re-arrangement",
    "listing_combo": "the effect is computed from the combo price, not a generic prior",
    "affiliate_sample": "no preset prior: measured after the first send",
    "affiliate_invite": "no preset prior: measured after the first send",
}


#: Owner decision 2026-11-16: a sized kind's floor scales with the change,
#: ``MIN_PRIOR_LIFT x min(1, size / REFERENCE_SIZE)``; ``size`` is a percent. A kind not listed
#: here has no size and keeps the flat floor. A size of 0 (or none) gives no floor.
REFERENCE_SIZE: dict[str, float] = {
    # owner F7 2026-11-16: a 10 % discount carries the full 5 % floor (was 4 %), as on TikTok
    "product_discount": 10.0,
    "price": 10.0,
    "flash_sale": 10.0,
    "program_registration": 10.0,
    # the ads-budget prior (3-25 %) is stated per ``config.ADS_BUDGET_STEP_PCT`` (20 %) of budget
    "ads_budget": 20.0,
}


def floor_prior_band(
    kind: str, p10: Decimal, p50: Decimal, p90: Decimal, size: float | None = None
) -> tuple[Decimal, Decimal, Decimal]:
    """Floor a generic-prior band: P50 := max(P50, floor), P90 := max(P90, P50), P10 unchanged but
    never above P50. The floor is 5 % flat, or scaled by ``size`` for a kind in
    :data:`REFERENCE_SIZE`. Exempt kinds, a sized kind with no size > 0 and a band with
    P50 <= 0 come back as they are."""
    if kind in FLOOR_EXEMPT or p50 <= 0:
        return p10, p50, p90
    floor = MIN_PRIOR_LIFT
    if kind in REFERENCE_SIZE:
        if size is None or size <= 0:
            return p10, p50, p90
        floor = MIN_PRIOR_LIFT * Decimal(str(min(1.0, size / REFERENCE_SIZE[kind])))
    new50 = max(p50, floor)
    return min(p10, new50), new50, max(p90, new50)
