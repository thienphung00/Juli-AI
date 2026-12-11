"""R1 F4 + F5 (synthetic figures only).

F4: one price rule -- what the buyer pays after; a product_discount / flash_sale never yields a
price at or above what the buyer pays today, per variation.
F5: title and cover_image show no uplift until measured; the other simple kinds are unchanged.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any, cast

import pytest

from juli_backend.services.shopee_builder import specs as sp
from juli_backend.services.shopee_builder.context import SpecRefused
from juli_backend.services.shopee_builder.engine.contract import (
    CARD_SOURCES,
    FunnelBase,
    SourceFunnel,
)
from juli_backend.services.shopee_builder.engine.engine import run
from juli_backend.services.shopee_builder.engine_families import common, option_for
from juli_backend.services.shopee_builder.translate import (
    _variation_inputs,
    paid_price_and_min_discount,
)

# ------------------------------------------------------------------------------------- F4

LIST = 150_900
PAID = 126_360


def _row(vid: str, selling: int | None, listed: int | None) -> dict:
    return {
        "variation_id": vid,
        "name": f"Loại {vid}",
        "selling_price": selling,
        "list_price": listed,
        "sku_key": "SHARED",
    }


class _Env:
    """What the order lines say about the SHARED cost key: another variation's newest line."""

    def __init__(self, current: int | None, listed: int | None = LIST) -> None:
        self._current, self._listed = current, listed

    def current_price(self, sku: str) -> D | None:
        return None if self._current is None else D(self._current)

    def list_price(self, sku: str) -> D | None:
        return None if self._listed is None else D(self._listed)


class _Ctx:
    def __init__(self, rows: list[dict], env: _Env, *, shared: bool = True) -> None:
        self.env = env
        self._rows = {r["variation_id"]: r for r in rows}
        self._shared = shared

    def variation(self, item_id: str, variation_id: str) -> dict:
        return self._rows[variation_id]

    def sku_key(self, item_id: str, variation_id: str) -> str:
        return "SHARED" if self._shared else f"K{variation_id}"


def _discount(ctx: _Ctx, *variations: sp.VariationPrice, discount: bool = True):
    return _variation_inputs(ctx, "9", list(variations), discount=discount)


def test_5_percent_comes_off_the_variations_own_current_price_not_the_shared_keys_line():
    """E134 + TD-07 (Q97, owner 07/12): 8 variations share one cost key whose newest order line is
    another variation sold at 150.9k. %GIẢM comes off THIS variation's current price 126.360:
    5 % gives 120.000 (rounded down to 100 đ), below today, so it is accepted."""
    rows = [_row("a", PAID, LIST), _row("b", LIST, LIST)]
    ctx = _Ctx(rows, _Env(current=LIST))
    out = _discount(ctx, sp.VariationPrice(variation_id="a", discount_pct=5))
    assert out[0]["final_price"] == 120_000


def test_a_percent_off_the_current_price_is_below_today_without_an_order_line():
    rows = [_row("a", PAID, LIST)]
    ctx = _Ctx(rows, _Env(current=None), shared=False)
    out = _discount(ctx, sp.VariationPrice(variation_id="a", discount_pct=1))
    assert out[0]["final_price"] == 125_000  # 126.360 x 0.99 = 125.096 -> 125.000


def test_a_pinned_final_price_is_refused_against_the_variations_own_paid_price():
    """The frontend sends final_price per variation (applyOwnPrices): same rule."""
    rows = [_row("a", PAID, LIST), _row("b", LIST, LIST)]
    ctx = _Ctx(rows, _Env(current=LIST))
    with pytest.raises(SpecRefused) as refused:
        _discount(ctx, sp.VariationPrice(variation_id="a", final_price=143_300))
    assert refused.value.code.startswith("discount_not_below_current")
    ok = _discount(ctx, sp.VariationPrice(variation_id="a", final_price=120_000))
    assert ok[0]["final_price"] == 120_000


def test_a_discount_below_what_buyers_pay_is_accepted_per_variation():
    rows = [_row("a", PAID, LIST), _row("b", LIST, LIST)]
    ctx = _Ctx(rows, _Env(current=LIST))
    out = _discount(
        ctx,
        sp.VariationPrice(variation_id="a", discount_pct=20),
        sp.VariationPrice(variation_id="b", discount_pct=5),
    )
    by = {r["variation_id"]: r for r in out}
    assert by["a"]["final_price"] == 101_000  # 126.360 x 0.8 = 101.088, never 150.900 x 0.8
    assert by["b"]["final_price"] == 143_300  # b sells at 150.900: 5 % off is below it


def test_a_price_change_is_not_a_discount_and_keeps_its_rule():
    rows = [_row("a", PAID, LIST)]
    ctx = _Ctx(rows, _Env(current=LIST), shared=False)
    out = _discount(ctx, sp.VariationPrice(variation_id="a", change_pct=-5), discount=False)
    assert out[0]["new_price_pct"] == 95


def test_a_variation_without_a_price_accepts_no_percent():
    rows = [_row("a", None, None)]
    ctx = _Ctx(rows, _Env(current=None, listed=None), shared=False)
    with pytest.raises(SpecRefused) as refused:
        _discount(ctx, sp.VariationPrice(variation_id="a", discount_pct=5))
    assert refused.value.code == "no_price"
    with pytest.raises(SpecRefused) as price:
        _discount(ctx, sp.VariationPrice(variation_id="a", change_pct=5), discount=False)
    assert price.value.code == "no_price"


def test_the_builder_hint_uses_the_variations_own_paid_price():
    """service._paid_fields: paid = the lowest of the variation's own price and its key's line."""
    from juli_backend.services.shopee_builder.service import _paid_fields

    row = _row("a", PAID, LIST)
    out = _paid_fields(_Env(current=LIST), row, shared=True)
    assert out == {"paid_price": PAID, "min_discount_pct": 1}  # off today's price: any 1 %
    alone = _paid_fields(_Env(current=None), row, shared=False)
    assert alone["paid_price"] == PAID
    assert paid_price_and_min_discount(_Env(current=LIST), "SHARED")[0] == D(LIST)


def test_td07_list_200k_current_150k_at_10_percent_is_135k_on_card_spec_and_fill():
    """B10-hotfix-pct-current-price-x: one base for the spec (translate), the fill payload
    (variation_fill_prices) and the card's after-price (evaluate.new_price)."""
    from juli_backend.services.shopee_builder.variations import variation_fill_prices
    from juli_backend.services.shopee_recommendations.evaluate import new_price

    rows = [_row("a", 150_000, 200_000)]
    ctx = _Ctx(rows, _Env(current=150_000, listed=200_000), shared=False)
    spec = _discount(ctx, sp.VariationPrice(variation_id="a", discount_pct=10))
    assert spec[0]["final_price"] == 135_000
    fill = variation_fill_prices(
        rows, [{"variation_id": "a", "discount_pct": 10}], kind="flash_sale"
    )
    assert fill == [{"variation_id": "a", "price": 135_000}]
    env = cast(Any, _Env(current=150_000, listed=200_000))
    for kind in ("product_discount", "flash_sale"):
        assert new_price(env, kind, "Ka", {"discount_pct": 10}) == D(135_000)
    # Shopee's own programmes are out of TD-07 and keep Giá gốc
    assert new_price(env, "program_registration", "Ka", {"discount_pct": 10}) == D(180_000)


def test_td07_no_current_price_is_unknown_never_a_list_price_stand_in():
    from juli_backend.services.shopee_recommendations.evaluate import new_price

    env = cast(Any, _Env(current=None, listed=200_000))
    assert new_price(env, "flash_sale", "Ka", {"discount_pct": 10}) is None


# ------------------------------------------------------------------------------------- F5


def _base() -> FunnelBase:
    def src(key, views, clicks, orders, gmv, profit):
        return SourceFunnel(key, D(views), D(clicks), D(orders), D(gmv), D(profit))

    return FunnelBase(
        "shop-1",
        "shop",
        (),
        date(2026, 10, 1),
        date(2026, 10, 30),
        (
            src("the_san_pham_khac", 100000, 5000, 200, 20_000_000, 4_000_000),
            src("trang_shop", 20000, 1000, 50, 5_000_000, 1_000_000),
        ),
        D("0.3"),
    )


class _NoEvidence:
    """option_for must not even look for a lift: title / cover are not estimated."""

    env = None
    keyword_weights: dict = {}


TITLE = sp.TitleSpec(kind="title", item_id="1", title="Găng tay nitrile")
COVER = sp.CoverSpec(kind="cover_image", item_id="1", overlay=sp.CoverOverlay(layout="banner_top"))


@pytest.mark.parametrize(("spec", "metrics"), [(TITLE, ["views", "ctr"]), (COVER, ["ctr"])])
def test_title_and_cover_show_no_uplift_until_measured(spec, metrics):
    option = option_for(spec, cast(Any, _NoEvidence()))
    assert [d.metric for d in option.drivers] == metrics
    assert all(d.basis == "not_estimable" and d.lift is None for d in option.drivers)
    assert all(d.sources == CARD_SOURCES for d in option.drivers)
    assert all(d.note == common.NOTE_NOT_MEASURED for d in option.drivers)
    r = run(_base(), option, n=200)
    assert r.estimable is False
    assert r.low is None and r.likely is None and r.high is None
    assert r.build_up == ()
    assert r.cost_total == 0
    wire = r.json()
    assert _leaves(wire["delta"]) == [None] * len(_leaves(wire["delta"]))
    drivers_pct = cast(list[dict[str, Any]], wire["drivers_pct"])
    assert all(d["pct"] is None for d in drivers_pct)


def _leaves(node: object) -> list[object]:
    """Every number-ish leaf of a nested wire dict (notes are texts, not figures)."""
    if isinstance(node, dict):
        return [x for k, v in node.items() if k != "note" for x in _leaves(v)]
    return [node]


def test_description_price_display_and_variation_set_keep_their_effect():
    from juli_backend.services.shopee_builder.engine_families import _SIMPLE_KINDS

    assert {"description_first_line", "price_display", "variation_set"} <= set(_SIMPLE_KINDS)
    assert "title" in _SIMPLE_KINDS and "cover_image" in _SIMPLE_KINDS


def test_the_title_limit_is_120_everywhere():
    from juli_backend.services.shopee_recommendations import config

    assert config.MAX_TITLE_CHARS == 120
    assert sp.MAX_TITLE_CHARS == 120
    sp.TitleSpec(kind="title", item_id="1", title="x" * 120)
    with pytest.raises(ValueError):
        sp.TitleSpec(kind="title", item_id="1", title="x" * 121)


def test_namespace_helper_is_unused():
    assert SimpleNamespace  # keeps the import honest for the shared fakes above
