"""Number formats (comma thousands, period decimals, spaced unit) and labels for the option card."""

from __future__ import annotations

from decimal import Decimal

SOURCE_LABELS: dict[str, str] = {
    "the_san_pham_khac": "Thẻ sản phẩm",
    "trang_shop": "Trang shop",
    "live": "Live",
    "video": "Video",
    "lien_ket": "Liên kết",
    "chenh_lech_nguon": "Chênh lệch nguồn",
}
DRIVER_LABELS: dict[str, str] = {"views": "Lượt xem", "ctr": "CTR", "ctor": "CTOR", "aov": "AOV"}


def _group(n: int) -> str:
    return f"{n:,}"


def vnd(x: Decimal | float) -> str:
    """44900 -> '44,900 đ' (whole đồng, ',' thousands, real minus)."""
    n = int(round(float(x)))
    return f"{'−' if n < 0 else ''}{_group(abs(n))} đ"


def count(x: Decimal | float) -> str:
    """Whole orders: 12.4 -> '12'; 1234 -> '1,234'; 0 < |x| < 1 -> '< 1'; 0 -> '0'."""
    v = abs(float(x))
    if v < 1e-9:
        return "0"
    if v < 1:
        return "< 1"
    return _group(int(v + 0.5))


def signed_orders(x: Decimal | float) -> str:
    """'+12 đơn' / '−3 đơn'; '< 1 đơn' (no sign) under one order; '0 đơn' for none."""
    n = count(x)
    if n in ("0", "< 1"):
        return f"{n} đơn"
    return f"{'+' if float(x) > 0 else '−'}{n} đơn"


def _shown(x: Decimal | float, kind: str) -> str:
    if kind == "ratio":
        return f"{float(x):.2f}"
    if kind == "count":
        return count(x)
    return _group(int(round(float(x))))


def vs_shopee(
    label: str, ours: Decimal | float | None, shopee: Decimal | float | None, kind: str
) -> str | None:
    """Owner #124 Q8: our own-product figure with Shopee's all-credited one beside it when they
    differ at the shown precision -- "ROAS 3,99 (Shopee: 5,81)"; equal or unknown -> ours alone.
    ``kind``: ratio (2 decimals) | money (whole, '.' thousands) | count (whole orders)."""
    if ours is None:
        return None
    mine = _shown(ours, kind)
    theirs = None if shopee is None else _shown(shopee, kind)
    return f"{label} {mine}" if theirs in (None, mine) else f"{label} {mine} (Shopee: {theirs})"
