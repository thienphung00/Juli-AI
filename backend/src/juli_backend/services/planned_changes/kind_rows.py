"""D372: the planned-changes sheet for every card kind a builder user can create (pure, no I/O).

The six listing kinds (``rows``) read the "Sau" column. Every other kind of
``manual.MANUAL_KINDS`` reads its own input columns (``INPUT_COLUMNS``): a row is turned into the
builder's ``VersionSpec`` (the one a person fills on the screen), so the importer builds the card
through ``translate.to_variant`` -> ``manual.build_variant`` -> ``manual.create_manual`` and has no
second card path or formula.

Kinds Juli no longer creates, or cannot create from a sheet, are recognised by name and refused
(``not_writable``) with the reason in Vietnamese; a name the sheet does not know stays
``unknown_kind`` (its message lists the accepted names).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from pydantic import TypeAdapter, ValidationError

from juli_backend.services.shopee_analytics.fee_table import fold
from juli_backend.services.shopee_builder import specs as sp
from juli_backend.services.shopee_recommendations.kinds import KINDS

# column key -> (header shown, accepted headers folded). Keys never repeat a ``rows.COLUMNS`` key.
INPUT_COLUMNS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("campaign", "Chiến dịch", ("chien dich", "campaign", "ma chien dich", "ten chien dich")),
    (
        "items",
        "Danh sách sản phẩm",
        ("danh sach san pham", "cac san pham", "nhieu san pham", "items", "item ids"),
    ),
    ("variation_id", "Mã phân loại", ("ma phan loai", "variation id", "variation_id")),
    (
        "budget",
        "Ngân sách ngày (đ)",
        ("ngan sach ngay (d)", "ngan sach ngay", "ngan sach", "daily budget", "budget"),
    ),
    (
        "roas",
        "Mục tiêu ROAS",
        ("muc tieu roas", "roas muc tieu", "roas", "roas target"),
    ),
    ("start", "Bắt đầu", ("bat dau", "ngay bat dau", "start")),
    ("end", "Kết thúc", ("ket thuc", "ngay ket thuc", "end")),
    (
        "name",
        "Tên chương trình",
        ("ten chuong trinh", "ten deal", "ten combo", "program name", "name"),
    ),
    ("discount_type", "Kiểu giảm", ("kieu giam", "loai giam", "discount type")),
    ("value", "Mức giảm", ("muc giam", "gia tri giam", "discount", "value")),
    (
        "min_spend",
        "Giá trị đơn hàng tối thiểu (đ)",
        (
            "gia tri don hang toi thieu (d)",
            "gia tri don hang toi thieu",
            "don toi thieu (d)",
            "don toi thieu",
            "min spend",
        ),
    ),
    ("max_value", "Giảm tối đa (đ)", ("giam toi da (d)", "giam toi da", "max value")),
    ("scope", "Phạm vi", ("pham vi", "scope", "loai voucher")),
    ("usage_limit", "Số lượt dùng", ("so luot dung", "usage limit", "so luong ma")),
    (
        "per_buyer_limit",
        "Giới hạn mỗi người",
        ("gioi han moi nguoi", "gioi han dat hang", "per buyer limit"),
    ),
    ("price", "Giá sau (đ)", ("gia sau (d)", "gia sau", "gia moi", "final price", "price")),
    ("change_pct", "Đổi giá (%)", ("doi gia (%)", "doi gia %", "doi gia", "change pct")),
    ("units", "Số lượng", ("so luong", "so luong ban", "units", "qty")),
    ("slot", "Khung giờ", ("khung gio", "slot", "slot start")),
    ("slot_hours", "Số giờ", ("so gio", "slot hours")),
    ("tiers", "Bậc giảm", ("bac giam", "tiers", "muc mua")),
    ("addons", "Sản phẩm mua kèm", ("san pham mua kem", "mua kem", "addons")),
    ("gift", "Quà tặng", ("qua tang", "gift")),
    ("trigger", "Điều kiện nhận quà", ("dieu kien nhan qua", "dieu kien", "trigger")),
    ("commission", "Hoa hồng (%)", ("hoa hong (%)", "hoa hong %", "hoa hong", "commission")),
)
INPUT_HEADERS: dict[str, str] = {k: h for k, h, _ in INPUT_COLUMNS}

SHOP_PLUS_REASON = (
    "Dịch vụ hiển thị Shop+ là chiến dịch tự động của Shopee: Juli không tạo thẻ thay đổi cho nó."
)
AUTO_CAMPAIGN_REASON = (
    "Chiến dịch tự động (GMV Max) không có thẻ thay đổi để tạo: Juli không ghi từ khoá, giá thầu "
    "hay ngân sách cho nó."
)
UNKNOWN_TYPE_REASON = "Chưa xác định được loại chiến dịch — chỉ nhập được DVHT Sản phẩm."
KEYWORD_REASON = "Juli không còn tạo thẻ từ khoá/giá thầu."
COMBO_REASON = "Trình tạo thẻ không còn tạo thẻ này (Listing combo mới)."
KOL_REASON = (
    "Thẻ này cần mã KOL trong báo cáo KOL của shop, mà một tệp kế hoạch không biết trước: "
    "tạo trong trình tạo thẻ."
)
GENERATED_REASON = "Thẻ này chỉ do Juli tự đề xuất, không tạo từ tệp kế hoạch."


@dataclass(frozen=True)
class KindDef:
    key: str
    #: the builder spec this kind fills, ``None`` = refused (``reason``)
    spec: str | None
    #: ``one`` = the product is the "Mã sản phẩm" column; ``many`` = that or "Danh sách sản phẩm";
    #: ``none`` = no product (a campaign or the whole shop)
    items: str
    required: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    reason: str = ""

    @property
    def label(self) -> str:
        return KINDS[self.key].label

    @property
    def writable(self) -> bool:
        return self.spec is not None


_OPT_WINDOW = ("start", "end")
_VOUCHER_OPT = (
    "scope",
    "items",
    "min_spend",
    "max_value",
    "usage_limit",
    "per_buyer_limit",
    "start",
    "end",
)

KIND_DEFS: tuple[KindDef, ...] = (
    KindDef(
        "ads_budget", "ads", "none", ("campaign", "budget"), _OPT_WINDOW,
        ("ngan sach", "doi ngan sach", "ngan sach ngay", "doi ngan sach ngay"),
    ),
    KindDef(
        "ads_roas_target", "ads", "none", ("campaign", "roas"), _OPT_WINDOW,
        ("roas", "doi roas", "roas muc tieu", "doi roas muc tieu"),
    ),
    KindDef(
        "ads_new_campaign", "ads_new", "many", ("budget", "start"),
        ("roas", "end", "name", "scope"),
        ("chien dich moi", "chien dich quang cao moi", "tao chien dich", "quang cao moi"),
    ),
    KindDef(
        "ads_add_product", "ads", "one", ("campaign",), _OPT_WINDOW,
        ("them san pham vao chien dich", 
            "them san pham vao chien dich nhom",
            "them vao chien dich"),
    ),
    KindDef(
        "ads_remove_product", "ads", "one", ("campaign",), _OPT_WINDOW,
        ("go san pham khoi chien dich", "go san pham khoi chien dich nhom", "go khoi chien dich"),
    ),
    KindDef(
        "product_discount", "product_discount", "many", (),
        ("value", "price", "variation_id", "name", "start", "end", "units", "per_buyer_limit"),
        ("chuong trinh cua shop", "giam gia", "chuong trinh giam gia", "khuyen mai"),
    ),
    KindDef(
        "price", "price", "one", (), ("price", "change_pct", "variation_id"),
        ("gia", "doi gia", "gia niem yet", "doi gia niem yet"),
    ),
    KindDef(
        "min_spend_voucher", "voucher", "none", ("discount_type", "value"), _VOUCHER_OPT,
        (
            "ma giam gia",
            "voucher",
            "ma giam gia don toi thieu",
            "ma giam gia · don toi thieu",
            "voucher don toi thieu",
        ),
    ),
    KindDef(
        "review_voucher", "voucher", "none", ("discount_type", "value"), _VOUCHER_OPT,
        (
            "ma giam gia khong don toi thieu",
            "ma giam gia · khong don toi thieu",
            "voucher khong don toi thieu",
        ),
    ),
    KindDef(
        "flash_sale", "flash_sale", "one", ("price", "units"),
        ("variation_id", "slot", "slot_hours", "per_buyer_limit"),
        ("flash sale", "flash sale cua shop", "flashsale"),
    ),
    KindDef(
        "bundle_deal", "combo", "many", ("discount_type", "tiers"),
        ("name", "per_buyer_limit", "start", "end"),
        ("combo khuyen mai", "combo", "combo multi", "combo_multi"),
    ),
    KindDef(
        "add_on", "add_on", "one", ("addons",), ("name", "units", "start", "end"),
        ("mua kem deal soc", "mua kem", "deal soc mua kem"),
    ),
    KindDef(
        "gift", "gift", "none", ("gift", "trigger"), ("name", "units", "start", "end"),
        ("mua de nhan qua", "qua tang", "deal soc qua tang"),
    ),
    KindDef(
        "variation_set", "variation_set", "one", (), (),
        ("phan loai hang", "tao set", "them set", "set phan loai"),
    ),
    KindDef(
        "affiliate_commission", "affiliate", "many", ("commission",), (),
        ("hoa hong", "doi hoa hong", "doi hoa hong chien dich mo rong", "hoa hong lien ket"),
    ),
    KindDef(
        "affiliate_target_campaign", "affiliate", "many", ("commission",), (),
        ("chien dich lien ket chi dinh", "chien dich lien ket chi dinh (kol)", "lien ket kol"),
    ),
    KindDef(
        "price_display", "price_display", "one", (), ("variation_id",),
        ("ghi don gia tren anh bia", "don gia tren anh bia", "hien thi gia", "ghi don gia"),
    ),
    # recognised and refused
    KindDef(
        "ads_keywords", None, "none", aliases=(
            "tu khoa va gia thau quang cao", "tu khoa quang cao", "gia thau", "tu khoa",
        ), reason=KEYWORD_REASON,
    ),
    KindDef("listing_combo", None, "none", aliases=("listing combo moi", "listing combo"),
            reason=COMBO_REASON),
    KindDef("affiliate_sample", None, "none", aliases=("gui mau cho kol", "gui mau"),
            reason=KOL_REASON),
    KindDef("affiliate_invite", None, "none", aliases=("moi kol",), reason=KOL_REASON),
    KindDef("ads_purpose", None, "none", aliases=("dat muc dich chien dich", "muc dich chien dich"),
            reason=GENERATED_REASON),
    KindDef("ads_pause", None, "none", aliases=("tam dung chien dich", "tam dung"),
            reason=GENERATED_REASON),
    KindDef("voucher_cap", None, "none",
            aliases=("giam gia tri / muc toi da voucher", "muc toi da voucher"),
            reason=GENERATED_REASON),
    KindDef("program_registration", None, "none",
            aliases=("dang ky chuong trinh shopee", "dang ky chuong trinh"),
            reason=GENERATED_REASON),
    KindDef("keyword", None, "none", aliases=("doi tu khoa chinh", "tu khoa chinh"),
            reason=GENERATED_REASON),
)  # fmt: skip
DEFS: dict[str, KindDef] = {d.key: d for d in KIND_DEFS}
WRITABLE: tuple[str, ...] = tuple(d.key for d in KIND_DEFS if d.writable)

#: kind key -> folded words the "Loại thay đổi" cell may hold (the key itself, the builder label)
KIND_ALIASES: dict[str, tuple[str, ...]] = {
    d.key: tuple(dict.fromkeys((d.key, fold(d.label), *d.aliases))) for d in KIND_DEFS
}

_SPEC: TypeAdapter[Any] = TypeAdapter(sp.VersionSpec)


# ------------------------------------------------------------------------------- cells


def _int(text: str) -> int | None:
    from juli_backend.services.planned_changes.rows import parse_money

    return parse_money(text)


def _num(text: str) -> float | None:
    t = text.strip().replace("%", "").replace(" ", "").replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def _ids(text: str) -> list[str]:
    out = [re.sub(r"\.0$", "", x.strip()) for x in re.split(r"[,;\s]+", text) if x.strip()]
    return list(dict.fromkeys(out))


_UNLIMITED = ("khong gioi han", "khong han muc", "unlimited")
_SYSTEM = ("he thong", "tu dong", "system", "shopee")


@dataclass
class Parsed:
    spec: dict[str, Any] | None
    #: ``(code, column header, detail)``
    problems: list[tuple[str, str, str]]
    items: list[str]


def _need(c: Mapping[str, str], kind: KindDef) -> list[tuple[str, str, str]]:
    return [
        ("missing_input", INPUT_HEADERS[k], "") for k in kind.required if not c.get(k, "").strip()
    ]


def _window(c: Mapping[str, str], today: date, out: dict[str, Any], bad: list[Any]) -> None:
    from juli_backend.services.planned_changes.rows import parse_date

    for key, field in (("start", "start"), ("end", "end")):
        text = c.get(key, "").strip()
        if not text:
            continue
        day = parse_date(text, today)
        if day is None:
            bad.append(("bad_input", INPUT_HEADERS[key], text))
        else:
            out[field] = day.isoformat()


def _variation_rows(c: Mapping[str, str], price_key: str, bad: list[Any]) -> list[dict[str, Any]]:
    vid = c.get("variation_id", "").strip()
    row: dict[str, Any] = {"variation_id": vid}
    price_text = c.get("price", "").strip()
    pct_text = c.get("change_pct", "").strip()
    if price_text:
        price = _int(price_text)
        if price is None:
            bad.append(("bad_input", INPUT_HEADERS["price"], price_text))
            return []
        row["final_price"] = price
    elif pct_text:
        pct = _num(pct_text)
        if pct is None:
            bad.append(("bad_input", INPUT_HEADERS["change_pct"], pct_text))
            return []
        row["change_pct"] = pct
    else:
        bad.append(("missing_input", INPUT_HEADERS[price_key], ""))
        return []
    return [row]


def _tiers(text: str, bad: list[Any]) -> list[dict[str, Any]]:
    """``2:5; 3:10`` = buy 2 -> 5, buy 3 -> 10 (a percent, an amount or a special price)."""
    out: list[dict[str, Any]] = []
    for part in re.split(r"[;\n]", text):
        if not part.strip():
            continue
        m = re.fullmatch(r"\s*(\d+)\s*[:=]\s*(.+?)\s*", part)
        value = _int(m[2]) if m and not m[2].strip().endswith("%") else _num(m[2]) if m else None
        if not m or value is None:
            bad.append(("bad_input", INPUT_HEADERS["tiers"], part.strip()))
            return []
        out.append({"qty": int(m[1]), "value": value})
    if len(out) > sp.MAX_COMBO_TIERS:
        bad.append(("bad_input", INPUT_HEADERS["tiers"], f"tối đa {sp.MAX_COMBO_TIERS} bậc"))
        return []
    return out


def _addons(text: str, bad: list[Any]) -> list[dict[str, Any]]:
    """``1002 = 50.000``, ``1003 = 20%`` (a price, or a percent off), ``; `` between add-ons;
    ``1002#v7 = 50.000`` names a variation."""
    out: list[dict[str, Any]] = []
    for part in re.split(r"[;\n]", text):
        if not part.strip():
            continue
        m = re.fullmatch(r"\s*([^\s=#]+)(?:#(\S+))?\s*[=:]\s*(.+?)\s*", part)
        if not m:
            bad.append(("bad_input", INPUT_HEADERS["addons"], part.strip()))
            return []
        row: dict[str, Any] = {"item_id": re.sub(r"\.0$", "", m[1]), "variation_id": m[2] or ""}
        if m[3].endswith("%"):
            pct = _num(m[3])
            if pct is None:
                bad.append(("bad_input", INPUT_HEADERS["addons"], part.strip()))
                return []
            row["pct"] = pct
        else:
            price = _int(m[3])
            if price is None:
                bad.append(("bad_input", INPUT_HEADERS["addons"], part.strip()))
                return []
            row["price"] = price
        out.append(row)
    if len(out) > sp.MAX_ADDONS:
        bad.append(("bad_input", INPUT_HEADERS["addons"], f"tối đa {sp.MAX_ADDONS} sản phẩm"))
        return []
    return out


def _gift(c: Mapping[str, str], bad: list[Any]) -> dict[str, Any] | None:
    """``1002`` = a listing as the gift; ``Tên quà | 5.000`` = a gift not sold (name | cost)."""
    text = c.get("gift", "").strip()
    qty = c.get("units", "").strip()
    out: dict[str, Any] = {}
    if "|" in text:
        name, cost = (x.strip() for x in text.split("|", 1))
        unit = _int(cost)
        if unit is None or not name:
            bad.append(("bad_input", INPUT_HEADERS["gift"], text))
            return None
        out.update({"label": name, "unit_cost": unit})
    else:
        out["item_id"] = re.sub(r"\.0$", "", text)
    if qty:
        n = _int(qty)
        if n is None:
            bad.append(("bad_input", INPUT_HEADERS["units"], qty))
            return None
        out["qty"] = n
    return out


def _trigger(text: str, bad: list[Any]) -> dict[str, Any] | None:
    """``mua 1001`` = buy that product; ``đơn 300.000`` = an order of at least that much."""
    t = fold(text).strip()
    m = re.fullmatch(r"mua\s+(\S+)", t)
    if m:
        return {"type": "buy_item", "item_id": re.sub(r"\.0$", "", m[1])}
    m = re.fullmatch(r"don\s+(.+)", t)
    amount = _int(m[1]) if m else None
    if amount is None:
        bad.append(("bad_input", INPUT_HEADERS["trigger"], text.strip()))
        return None
    return {"type": "min_spend", "amount": amount}


def _scope(text: str) -> str | None:
    t = fold(text).strip()
    table = {
        "shop": ("", "shop", "toan shop", "ca shop"),
        "product": ("product", "san pham", "theo san pham"),
        "follower": ("follower", "nguoi theo doi", "khach moi", "new buyer"),
        "livestream": ("livestream", "live", "video", "livestream / video", "video / livestream"),
    }
    for key, words in table.items():
        if t in words:
            return key
    return None


def _discount_type(text: str, allowed: tuple[str, ...]) -> str | None:
    t = fold(text).strip().replace(" ", "")
    table = {
        "pct": ("%", "pct", "phantram", "giam%", "percent"),
        "amount": ("d", "đ", "amount", "sotien", "giamsotien", "vnd"),
        "special_price": ("giadacbiet", "special_price", "dacbiet"),
    }
    for key, words in table.items():
        if t in words and key in allowed:
            return key
    return None


# ---------------------------------------------------------------------------- the specs


def _ads(
    d: KindDef, c: Mapping[str, str], item: str, today: date, bad: list[Any]
) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": "ads"}
    if d.key == "ads_budget":
        out["lever"] = "budget"
        text = c.get("budget", "").strip()
        if fold(text) in _UNLIMITED:
            out["unlimited"] = True
        elif text:
            money = _int(text)
            if money is None:
                bad.append(("bad_input", INPUT_HEADERS["budget"], text))
            out["daily_budget"] = money
    elif d.key == "ads_roas_target":
        out["lever"] = "roas"
        text = c.get("roas", "").strip()
        if fold(text) in _SYSTEM:
            out["roas_mode"] = "system"
        elif text:
            roas = _num(text)
            if roas is None:
                bad.append(("bad_input", INPUT_HEADERS["roas"], text))
            out.update({"roas_mode": "custom", "roas_target": roas})
    else:
        out["lever"] = "add_product" if d.key == "ads_add_product" else "remove_product"
        out["item_id"] = item
    out["campaign_key"] = c.get("campaign", "").strip()
    _window(c, today, out, bad)
    return out


def _ads_new(c: Mapping[str, str], items: list[str], today: date, bad: list[Any]) -> dict[str, Any]:
    scope = fold(c.get("scope", ""))
    out: dict[str, Any] = {
        "kind": "ads_new",
        "campaign": "single"
        if scope in ("don", "single")
        else "group"
        if scope
        else ("group" if len(items) != 1 else "single"),
        "item_ids": items,
    }
    budget = _int(c.get("budget", ""))
    if budget is None and c.get("budget", "").strip():
        bad.append(("bad_input", INPUT_HEADERS["budget"], c["budget"].strip()))
    out["daily_budget"] = budget
    roas_text = c.get("roas", "").strip()
    if roas_text and fold(roas_text) not in _SYSTEM:
        roas = _num(roas_text)
        if roas is None:
            bad.append(("bad_input", INPUT_HEADERS["roas"], roas_text))
        out["roas_target"] = roas
    if c.get("name", "").strip():
        out["name"] = c["name"].strip()
    _window(c, today, out, bad)
    return out


def _voucher(
    d: KindDef, c: Mapping[str, str], items: list[str], today: date, bad: list[Any]
) -> dict[str, Any]:
    scope = _scope(c.get("scope", "")) or ("product" if items else "shop")
    if c.get("scope", "").strip() and _scope(c["scope"]) is None:
        bad.append(("bad_input", INPUT_HEADERS["scope"], c["scope"].strip()))
    dtype = _discount_type(c.get("discount_type", ""), ("pct", "amount"))
    if c.get("discount_type", "").strip() and dtype is None:
        bad.append(("bad_input", INPUT_HEADERS["discount_type"], c["discount_type"].strip()))
    out: dict[str, Any] = {
        "kind": "voucher",
        "scope": scope,
        "discount_type": dtype,
        "item_ids": items if scope == "product" else [],
    }
    value = _num(c.get("value", "")) if dtype == "pct" else _int(c.get("value", ""))
    if value is None and c.get("value", "").strip():
        bad.append(("bad_input", INPUT_HEADERS["value"], c["value"].strip()))
    out["value"] = value
    for key, field in (("min_spend", "min_spend"), ("max_value", "max_value")):
        text = c.get(key, "").strip()
        if text:
            money = _int(text)
            if money is None:
                bad.append(("bad_input", INPUT_HEADERS[key], text))
            out[field] = money
    if d.key == "review_voucher":
        out["min_spend"] = 0
    for key, field in (("usage_limit", "usage_limit"), ("per_buyer_limit", "per_buyer_limit")):
        text = c.get(key, "").strip()
        if text:
            n = _int(text)
            if n is None:
                bad.append(("bad_input", INPUT_HEADERS[key], text))
            out[field] = n
    _window(c, today, out, bad)
    return out


def _product_discount(
    c: Mapping[str, str], items: list[str], today: date, bad: list[Any]
) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": "product_discount"}
    if c.get("value", "").strip():
        pct = _num(c["value"])
        if pct is None:
            bad.append(("bad_input", INPUT_HEADERS["value"], c["value"].strip()))
        out.update({"targets": items, "discount_pct": pct})
    elif c.get("price", "").strip():
        rows = _variation_rows(c, "price", bad)
        out.update({"item_id": items[0] if items else "", "variations": rows})
        if len(items) > 1:
            bad.append(
                ("bad_input", INPUT_HEADERS["items"], "một giá cố định chỉ cho một sản phẩm")
            )
    else:
        bad.append(("missing_input", INPUT_HEADERS["value"], "Mức giảm hoặc Giá sau"))
    if c.get("name", "").strip():
        out["name"] = c["name"].strip()
    for key, field in (("units", "promo_qty"), ("per_buyer_limit", "per_buyer_limit")):
        text = c.get(key, "").strip()
        if text:
            n = _int(text)
            if n is None:
                bad.append(("bad_input", INPUT_HEADERS[key], text))
            out[field] = n
    _window(c, today, out, bad)
    return out


def _spec_of(
    d: KindDef,
    c: Mapping[str, str],
    item: str,
    items: list[str],
    after_text: str,
    today: date,
    bad: list[Any],
) -> dict[str, Any]:
    if d.spec == "ads":
        return _ads(d, c, item, today, bad)
    if d.spec == "ads_new":
        return _ads_new(c, items, today, bad)
    if d.spec == "voucher":
        return _voucher(d, c, items, today, bad)
    if d.spec == "product_discount":
        return _product_discount(c, items, today, bad)
    out: dict[str, Any]
    if d.spec == "price":
        out = {"kind": "price", "item_id": item, "variations": _variation_rows(c, "price", bad)}
    elif d.spec == "flash_sale":
        units = _int(c.get("units", ""))
        out = {
            "kind": "flash_sale",
            "item_id": item,
            "variations": _variation_rows({**c, "change_pct": ""}, "price", bad),
            "units": units,
        }
        if c.get("slot", "").strip():
            out["slot_start"] = c["slot"].strip()
        for key, field in (("slot_hours", "slot_hours"), ("per_buyer_limit", "purchase_limit")):
            if c.get(key, "").strip():
                n = _int(c[key])
                if n is None:
                    bad.append(("bad_input", INPUT_HEADERS[key], c[key].strip()))
                out[field] = n
    elif d.spec == "combo":
        dtype = _discount_type(c.get("discount_type", ""), ("pct", "amount", "special_price"))
        if c.get("discount_type", "").strip() and dtype is None:
            bad.append(("bad_input", INPUT_HEADERS["discount_type"], c["discount_type"].strip()))
        out = {
            "kind": "combo",
            "item_ids": items,
            "discount_type": dtype,
            "tiers": _tiers(c.get("tiers", ""), bad),
        }
        if c.get("name", "").strip():
            out["name"] = c["name"].strip()
        if c.get("per_buyer_limit", "").strip():
            out["purchase_limit"] = _int(c["per_buyer_limit"])
        _window(c, today, out, bad)
    elif d.spec == "add_on":
        out = {"kind": "add_on", "main_item_id": item, "addons": _addons(c.get("addons", ""), bad)}
        if c.get("name", "").strip():
            out["name"] = c["name"].strip()
        if c.get("units", "").strip():
            out["addon_limit"] = _int(c["units"])
        _window(c, today, out, bad)
    elif d.spec == "gift":
        out = {
            "kind": "gift",
            "gift": _gift(c, bad) or {},
            "trigger": _trigger(c.get("trigger", ""), bad) or {},
        }
        if c.get("name", "").strip():
            out["name"] = c["name"].strip()
        _window(c, today, out, bad)
    elif d.spec == "variation_set":
        from juli_backend.services.planned_changes.rows import parse_variations

        parsed = parse_variations(after_text)
        rows = (parsed or {}).get("variations") or []
        if parsed is None or not rows or any(not r.get("name") or not r.get("price") for r in rows):
            bad.append(("bad_variations", "Sau", after_text[:60]))
            rows = []
        out = {
            "kind": "variation_set",
            "item_id": item,
            "new_variations": rows,
            "hide_item_ids": (parsed or {}).get("hide_items") or [],
        }
    elif d.spec == "affiliate":
        pct = _num(c.get("commission", ""))
        if pct is None and c.get("commission", "").strip():
            bad.append(("bad_input", INPUT_HEADERS["commission"], c["commission"].strip()))
        out = {
            "kind": "affiliate",
            "commission_pct": pct,
            "target_campaign": d.key == "affiliate_target_campaign",
        }
        if len(items) > 1:
            out["targets"] = items
        else:
            out["item_id"] = items[0] if items else ""
    elif d.spec == "price_display":
        out = {"kind": "price_display", "item_id": item}
        if c.get("variation_id", "").strip():
            out["variation_id"] = c["variation_id"].strip()
        if after_text.strip():
            out["text"] = after_text.strip()[:60]
    else:  # pragma: no cover - every writable kind has a branch
        raise KeyError(d.key)
    return out


def parse_inputs(
    kind: str,
    cells: Mapping[str, str],
    *,
    item_id: str,
    after_text: str,
    today: date,
    cell_of: Callable[[str], str] | None = None,
) -> Parsed:
    """The builder spec one row of ``kind`` describes, with the row-level problems."""
    d = DEFS[kind]
    problems: list[tuple[str, str, str]] = _need(cells, d)
    items = _ids(cells.get("items", ""))
    if len(items) > sp.MAX_COMBO_PRODUCTS:  # the builder's own most (D372 verifier)
        problems.append(("bad_input", INPUT_HEADERS["items"], f"tối đa {sp.MAX_COMBO_PRODUCTS}"))
        items = items[: sp.MAX_COMBO_PRODUCTS]
    if d.items == "many":
        items = list(dict.fromkeys([*([item_id] if item_id else []), *items]))
        if not items:
            problems.append(("missing_input", "Mã sản phẩm", ""))
    elif d.items == "one":
        items = [item_id] if item_id else []
        if not item_id:
            problems.append(("missing_input", "Mã sản phẩm", ""))
    elif d.key in ("min_spend_voucher", "review_voucher"):
        pass
    else:
        items = []
    if kind == "variation_set" and not after_text.strip():
        problems.append(("missing_input", "Sau", ""))
    raw = _spec_of(d, cells, item_id if item_id else "", items, after_text, today, problems)
    if any(code == "missing_input" for code, _, _ in problems):
        return Parsed(None, problems, items)
    if any(code in ("bad_input", "bad_variations") for code, _, _ in problems):
        return Parsed(None, problems, items)
    try:
        spec = _SPEC.validate_python(raw)
    except ValidationError as exc:
        err = exc.errors()[0]
        where = ".".join(str(x) for x in err.get("loc", ()) if not isinstance(x, int))
        detail = str(err.get("msg", "")).removeprefix("Value error, ")
        problems.append(("bad_input", INPUT_HEADERS.get(where, where), detail[:120]))
        return Parsed(None, problems, items)
    return Parsed(sp.as_json(spec), problems, sp.items_of(spec))


# ------------------------------------------------------------------------------- guide


def columns_of(kind: str) -> tuple[list[str], list[str]]:
    """``(required, optional)`` column headers a kind reads, for the "Hướng dẫn" sheet."""
    d = DEFS[kind]
    required = ["Mã (ref)", "Loại thay đổi"]
    optional: list[str] = []
    if d.items == "one":
        required.append("Mã sản phẩm")
    elif d.items == "many":
        required.append("Mã sản phẩm hoặc Danh sách sản phẩm")
    required += [INPUT_HEADERS[k] for k in d.required]
    optional += [INPUT_HEADERS[k] for k in d.optional]
    if kind == "variation_set":
        required.append("Sau")
    if kind == "price_display":
        optional.append("Sau")
    return required, optional


#: How each listing kind reads the "Sau" column (``rows._parse_after``): a value the row cannot do
#: without ("required": an empty one is ``empty_after`` / ``bad_variations``), one it may carry
#: ("optional": the relist stock), or none ("none": hiding takes no value). A test runs every
#: kind through the importer, so this table cannot drift from it.
AFTER_COLUMN: dict[str, str] = {
    "title": "required",
    "description_first_line": "required",
    "cover_image": "required",
    "variation_restructure": "required",
    "listing_relist": "optional",
    "listing_hide": "none",
}


def column_keys_of(kind: str) -> tuple[list[str], list[str]]:
    """``(required, optional)`` column KEYS a kind reads: the machine form of :func:`columns_of`
    (same rules, one source). The six listing kinds (no ``DEFS`` entry) read the original columns.
    A ``many`` kind needs "items" (the list) or "item_id" (one product): ``items`` is required and
    ``item_id`` is the optional alternative."""
    d = DEFS.get(kind)
    if d is None:
        use = AFTER_COLUMN[kind]
        required = ["ref", "kind", "item_id", *(["after"] if use == "required" else [])]
        return required, ["after"] if use == "optional" else []
    required = ["ref", "kind"]
    optional: list[str] = []
    if d.items == "one":
        required.append("item_id")
    elif d.items == "many":
        required.append("items")
        optional.append("item_id")
    required += list(d.required)
    optional += [k for k in d.optional if k not in optional and k not in required]
    if kind == "variation_set":
        required.append("after")
    if kind == "price_display":
        optional.append("after")
    return required, optional


def unknown_kind_message(accepted: list[str]) -> str:
    return "Chọn một trong: " + " / ".join(accepted)
