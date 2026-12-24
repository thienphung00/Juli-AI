"""ETL-G1 gap 21 (Q219, D609): each channel's profit before and after each discount type.

The registry's ``channel_profit_before_discount_<ch>`` = ``channel_profit_<ch>`` + the discount's
amount x the channel's GMV share; the discount type is a dimension (``metrics.discounts``). Combo
has a real amount (the known-order lines' combo discount); shop, product and smart voucher are
"—" (``None``) with a reason, never 0. The shop's channel split carries the block, computed from
what the view already holds (0 new queries). Synthetic shop, invented figures.
"""

from __future__ import annotations

from decimal import Decimal as D
from typing import Any

import pytest

from juli_backend.services.metrics import discounts
from juli_backend.services.metrics.compute import raw_value
from juli_backend.services.metrics.registry import METRICS
from juli_backend.services.shopee_analytics import channel_split, materialize
from tests.support.shopee_analytics import CUR_END, CUR_START
from tests.support.sql_counter import SqlCounter
from tests.unit.test_g1_one_known_order_rule import _shop

pytestmark = pytest.mark.timeout(180)

CHANNELS = ("organic", "ads", "affiliate")


def test_every_channel_has_a_before_discount_profit_row() -> None:
    for ch in CHANNELS:
        metric = METRICS[f"channel_profit_before_discount_{ch}"]
        assert metric.summable is False
        assert metric.basis == METRICS[f"channel_profit_{ch}"].basis


def test_before_discount_adds_the_discount_times_the_channel_share_back() -> None:
    comps = {"gmv": D(1000), "discount_amount": D(100), "affiliate_gmv": D(250)}
    given = {"channel_profit_affiliate": D(40), "channel_gmv_affiliate": D(250)}
    got = raw_value("channel_profit_before_discount_affiliate", comps, given=given)
    assert got == D(40) + D(100) * D(250) / D(1000)


def test_combo_is_read_and_the_voucher_types_are_unknown_with_a_reason() -> None:
    amounts = discounts.discount_amounts({"offer_combo": D(35_000), "offer_voucher": D(9)})
    assert set(amounts) == set(discounts.DISCOUNT_TYPES)
    assert amounts[discounts.COMBO].value == D(35_000)
    assert amounts[discounts.COMBO].reason is None
    for kind in (discounts.SHOP_VOUCHER, discounts.PRODUCT_VOUCHER):
        assert amounts[kind].value is None
        assert amounts[kind].reason == discounts.REASON_VOUCHER_TYPE_UNKNOWN
    smart = amounts[discounts.SMART_VOUCHER]
    assert smart.value is None and smart.reason == discounts.REASON_SMART_VOUCHER_NOT_READ


def test_an_unknown_combo_amount_is_none_not_zero() -> None:
    combo = discounts.discount_amounts({})[discounts.COMBO]
    assert combo.value is None
    assert combo.reason == discounts.REASON_AMOUNT_UNKNOWN


def test_the_owner_approved_copy_d612() -> None:
    for ch in CHANNELS:
        assert METRICS[f"channel_profit_before_discount_{ch}"].short_vi == "LN trước ƯĐ"
    assert METRICS["channel_profit_before_discount_ads"].label_vi == (
        "Lợi nhuận Quảng cáo trước ưu đãi"
    )
    assert dict(discounts.DISCOUNT_TYPE_LABELS_VI) == {
        discounts.SHOP_VOUCHER: "Voucher shop",
        discounts.PRODUCT_VOUCHER: "Voucher sản phẩm",
        discounts.SMART_VOUCHER: "Voucher thông minh (DVHT)",
        discounts.COMBO: "Combo",
    }
    assert dict(discounts.REASON_TEXT_VI) == {
        discounts.REASON_VOUCHER_TYPE_UNKNOWN: "Chưa tách được loại voucher: dữ liệu đơn hàng "
        "chưa cho biết voucher nào là voucher shop, voucher nào là voucher sản phẩm.",
        discounts.REASON_SMART_VOUCHER_NOT_READ: "Chưa đọc được chi phí voucher thông minh "
        "(DVHT) cho kỳ này.",
        discounts.REASON_AMOUNT_UNKNOWN: "Chưa đủ dữ liệu: kỳ này chưa có đơn nào đủ chi phí "
        "để tính số tiền combo.",
        discounts.REASON_PROFIT_WITHHELD: "Lợi nhuận kỳ này chưa hiện vì chưa đủ giá vốn, nên "
        "lợi nhuận trước ưu đãi cũng chưa hiện.",
    }


async def _split(session: Any, shop_id: Any) -> dict[str, Any]:
    await materialize.backfill_shop(session, shop_id)
    await session.flush()
    body = await channel_split.channel_split(
        session, shop_id, period="custom", start=CUR_START, end=CUR_END
    )
    return body


async def test_the_shop_split_shows_combo_before_and_after_per_channel(session) -> None:
    shop_id = await _shop(session, bundle=5_000)
    body = await _split(session, shop_id)
    split = body["profit_split"]
    block = split["before_discount"]
    gmv = D(str(body["kpis"]["gmv"]))
    combo = D(7 * 5_000)  # the known orders' combo discount (order 50 has none)
    for ch in CHANNELS:
        after = D(str(split["rows"][ch]["profit"]))
        share = D(str(split["rows"][ch]["gmv"])) / gmv
        before = D(str(block["rows"][ch][discounts.COMBO]))
        assert abs(before - (after + combo * share)) < D("0.01")
        for kind in (discounts.SHOP_VOUCHER, discounts.PRODUCT_VOUCHER, discounts.SMART_VOUCHER):
            assert block["rows"][ch][kind] is None
    assert block["reasons"] == {
        discounts.SHOP_VOUCHER: discounts.REASON_VOUCHER_TYPE_UNKNOWN,
        discounts.PRODUCT_VOUCHER: discounts.REASON_VOUCHER_TYPE_UNKNOWN,
        discounts.SMART_VOUCHER: discounts.REASON_SMART_VOUCHER_NOT_READ,
    }
    assert block["labels"] == dict(discounts.DISCOUNT_TYPE_LABELS_VI)
    assert (
        block["reason_text"][discounts.SHOP_VOUCHER]
        == (discounts.REASON_TEXT_VI[discounts.REASON_VOUCHER_TYPE_UNKNOWN])
    )


async def test_a_withheld_profit_withholds_every_before_discount_cell(session) -> None:
    shop_id = await _shop(session, unknown_deal=400_000, bundle=5_000)  # outside the D98 band
    split = (await _split(session, shop_id))["profit_split"]
    block = split["before_discount"]
    assert all(split["rows"][ch]["profit"] is None for ch in CHANNELS)
    assert all(v is None for ch in CHANNELS for v in block["rows"][ch].values())
    assert block["reasons"][discounts.COMBO] == channel_split.BEFORE_DISCOUNT_WITHHELD
    assert block["reasons"][discounts.SHOP_VOUCHER] == discounts.REASON_VOUCHER_TYPE_UNKNOWN


async def test_a_profit_withheld_for_missing_ads_data_claims_no_gia_von_note(session) -> None:
    shop_id = await _shop(session, bundle=5_000, ads=False)  # costs known, no ads data read
    split = (await _split(session, shop_id))["profit_split"]
    block = split["before_discount"]
    assert all(split["rows"][ch]["profit"] is None for ch in CHANNELS)
    assert all(v is None for ch in CHANNELS for v in block["rows"][ch].values())
    assert discounts.COMBO not in block["reasons"]  # "—" with no note, never "chưa đủ giá vốn"
    assert discounts.REASON_PROFIT_WITHHELD not in block["reasons"].values()
    assert block["reasons"][discounts.SHOP_VOUCHER] == discounts.REASON_VOUCHER_TYPE_UNKNOWN


async def test_before_discount_reads_nothing_from_the_database(session) -> None:
    shop_id = await _shop(session, bundle=5_000)
    await _split(session, shop_id)
    view, split, gmv = _captured.get("args") or (None, None, None)
    assert view is not None, "channel_split did not build the block"
    counter = SqlCounter.attach(session.bind)
    with counter.measure() as seen:
        again = channel_split.before_discount(view, split, gmv)
    assert seen.round_trips == 0, seen.describe()
    assert again["rows"]["ads"][discounts.COMBO] is not None


_captured: dict[str, Any] = {}


@pytest.fixture(autouse=True)
def _capture_before_discount(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the arguments of the shop's before-discount call (the view the split already holds)."""
    real = channel_split.before_discount
    _captured.clear()

    def spy(view: Any, split: Any, gmv: Any, *, cost_gate: bool = False) -> dict[str, Any]:
        _captured["args"] = (view, split, gmv)
        return real(view, split, gmv, cost_gate=cost_gate)

    monkeypatch.setattr(channel_split, "before_discount", spy)
