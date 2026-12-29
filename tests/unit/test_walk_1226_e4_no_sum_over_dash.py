"""GAP-walk-e4 (owner-screen-1226): a Tổng cell never sums over an unknown ("—") row. The shape
of the walk: the window's cancelled-after-confirmation total is incomplete (some days carry no
cancelled figure, owner Q95), so "Cả shop" is "—" beside its partial cancelled row; the products
add up to the shop. The Theo sản phẩm Tổng GMV used to be ``=SUM(C..)`` over that dash (a
precise-looking part of the shop). When a row of a column is "—", Tổng is the shop's own figure
(the overview's), else "—". Synthetic figures, the data built by collect's own row functions."""

from __future__ import annotations

import re
from datetime import date

from juli_backend.domains.exports.services import tong_quan_xlsx as tq
from juli_backend.domains.exports.services.collect import _residual, with_cancelled_row

CH = ("organic", "ads", "affiliate")


def _fig(gmv: float, orders: float, profit: float | None, chans: tuple[float, ...]) -> tq.Figures:
    return tq.Figures(
        gmv=gmv,
        orders=orders,
        profit=profit,
        ads_cost=100.0,
        aff_cost=0.0,
        offer_cost=0.0,
        channels={k: tq.Channel(gmv=g, orders=1.0) for k, g in zip(CH, chans, strict=True)},
    )


def _data() -> tq.TongQuanData:
    shop = _fig(1_000_000, 10, 300_000, (600_000, 300_000, 100_000))
    p1 = _fig(700_000, 7, 260_000, (420_000, 210_000, 70_000))
    p2 = _fig(300_000, 3, None, (180_000, 90_000, 30_000))
    products = [
        tq.ProductRow("P1", "Áo", p1, tq.Figures()),
        tq.ProductRow("P2", "Quần", p2, tq.Figures()),
    ]
    rest = tq.ProductRow(
        tq.SHOP_ROW_LABEL,
        tq.SHOP_ROW_NAME,
        _residual(shop, [p.now for p in products]),
        tq.Figures(),
    )
    rows = with_cancelled_row(rest, (90_000, 1), (0.0, 0.0), now_complete=False)
    days = [
        tq.DayRow(
            date(2026, 12, 1),
            {"organic": 300_000, "ads": 150_000, "affiliate": 50_000},
            {"organic": 3, "ads": 1, "affiliate": 1},
            ads_cost=50.0, aff_cost=0.0, offer_cost=0.0, profit=None,
            total_gmv=500_000, total_orders=5,
        ),
        tq.DayRow(
            date(2026, 12, 2),
            {"organic": 300_000, "ads": 150_000, "affiliate": 50_000},
            {"organic": 3, "ads": 1, "affiliate": 1},
            ads_cost=50.0, aff_cost=0.0, offer_cost=0.0, profit=140_000,
            total_gmv=500_000, total_orders=5,
        ),
    ]  # fmt: skip
    return tq.TongQuanData(
        shop_name="s",
        start=date(2026, 12, 1),
        end=date(2026, 12, 2),
        prev_start=date(2026, 11, 29),
        prev_end=date(2026, 11, 30),
        now=shop,
        prev=tq.Figures(),
        days=days,
        products=[*products, *rows],
    )


def _total_row(ws) -> int:
    return next(r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == "Tổng")


_SUM = re.compile(r"^=SUM\(([A-Z]+)(\d+):([A-Z]+)(\d+)\)$")


def _dashy(ws, v: object, seen: int = 0) -> bool:
    """A "—" cell, or a SUM formula over a range holding one (a row's own SUM over its
    channels counts only when one of them is "—")."""
    from openpyxl.utils import column_index_from_string

    if v == tq.DASH:
        return True
    m = _SUM.match(v) if isinstance(v, str) else None
    if m is None or seen > 3:
        return False
    c1, c2 = column_index_from_string(m[1]), column_index_from_string(m[3])
    return any(
        _dashy(ws, ws.cell(r, c).value, seen + 1)
        for r in range(int(m[2]), int(m[4]) + 1)
        for c in range(c1, c2 + 1)
    )


def _sums_over_a_dash(ws) -> list[str]:
    """The Tổng cells of a sheet that are a SUM over a "—" cell."""
    total = _total_row(ws)
    return [
        f"{ws.title}!{ws.cell(total, c).coordinate}={ws.cell(total, c).value}"
        for c in range(2, ws.max_column + 1)
        if _SUM.match(str(ws.cell(total, c).value)) and _dashy(ws, ws.cell(total, c).value)
    ]


def test_the_product_sheet_total_gmv_is_the_shops_when_cả_shop_is_a_dash() -> None:
    data = _data()
    wb = tq.build(data)
    ws = wb[tq.SHEET_PRODUCT]
    total = _total_row(ws)
    shop_r = next(r for r in range(tq.P_FIRST, total) if ws.cell(r, 1).value == tq.SHOP_ROW_LABEL)
    assert ws.cell(shop_r, 3).value == tq.DASH  # Q95: the rest of an incomplete period
    assert ws.cell(total, 3).value == 1_000_000  # the overview's GMV, never a part's sum
    assert ws.cell(total, 5).value == 300_000  # profit: a product row is "—"


def test_no_total_cell_sums_over_a_dash() -> None:
    wb = tq.build(_data())
    bad = [
        b
        for name in (tq.SHEET_PRODUCT, tq.SHEET_DAY, tq.SHEET_CHANNEL)
        for b in _sums_over_a_dash(wb[name])
    ]
    assert bad == []
