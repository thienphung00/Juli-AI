"""Batch 1203b: the learned per-shop flat PiShip line and the per-item phí cố định rate. All
amounts are synthetic; the shape (flat per order from an effective date, 0 before) is the one the
back-test found on a settled shop."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

import sqlalchemy as sa

from juli_backend.services.metrics import registry
from juli_backend.services.shopee_analytics import fee_table, loaders
from juli_backend.services.shopee_analytics.catalog import Catalog
from juli_backend.services.shopee_analytics.engine import (
    build_fee_context,
    profit_pairs,
    resolve_costs,
    to_shop_lines,
)
from juli_backend.services.shopee_analytics.rules_view import read_rules
from juli_backend.services.shopee_profit.fees import (
    INFRASTRUCTURE_FEE,
    TRANSACTION_FEE_RATE,
    FeeFormula,
    FeeKind,
    FeeSchedule,
    shopee_vn_non_mall,
)
from juli_backend.services.shopee_profit.income import FEE_PISHIP
from tests.unit.test_shopee_income_engine import CATALOG, RULES, _raw

D = Decimal
START = date(2026, 10, 22)
FLAT = D(2_700)


def _orders(first: date, n: int, amount: Decimal | None = FLAT):
    """n settled orders, one per day from ``first``, each charged ``amount`` of PiShip."""
    return [(first + timedelta(days=i), amount) for i in range(n)]


# ------------------------------------------------------------------ the registry owns the numbers


def test_fee_constants_come_from_the_registry():
    assert TRANSACTION_FEE_RATE == registry.FEE_TRANSACTION_RATE == D("0.06")
    assert INFRASTRUCTURE_FEE == registry.FEE_INFRASTRUCTURE_VND == D(3000)
    assert fee_table.DEFAULT_FIXED_FEE_RATE == registry.FEE_DEFAULT_FIXED_RATE == D("0.105")
    assert [c.rate for c in fee_table.SEED_CATEGORIES] == [
        D("0.15"),
        D("0.10"),
        D("0.105"),
        D("0.105"),
        D("0.10"),
        D("0.16"),
    ]


# ------------------------------------------------------------------ the PiShip learner


def test_a_shop_whose_orders_carry_piship_is_enrolled_with_the_flat_amount_and_first_day():
    rows = _orders(date(2026, 10, 20), 2, D(0)) + _orders(START, 20)
    assert fee_table.learn_piship_line_recent(rows) == fee_table.PiShipLine(FLAT, START)


def test_a_shop_with_no_piship_rows_is_not_enrolled():
    assert fee_table.learn_piship_line_recent(_orders(START, 30, None)) is None
    assert fee_table.learn_piship_line_recent(_orders(START, 30, D(0))) is None
    assert fee_table.learn_piship_line_recent([]) is None


def test_too_few_piship_orders_do_not_enrol_the_shop():
    assert fee_table.learn_piship_line_recent(_orders(START, 4)) is None
    assert fee_table.learn_piship_line_recent(_orders(START, 5)) is not None


def test_a_shop_where_under_half_the_orders_since_the_first_charge_carry_it_is_not_enrolled():
    rows = _orders(START, 5) + _orders(START + timedelta(days=5), 6, None)
    assert fee_table.learn_piship_line_recent(rows) is None


def test_the_piship_window_is_the_newest_90_days_and_the_amount_the_median():
    old = _orders(date(2026, 1, 1), 10, D(1_000))
    recent = _orders(date(2026, 10, 1), 30, D(2_700))
    line = fee_table.learn_piship_line_recent([*old, *recent])
    assert line is not None and line.amount == D(2_700)
    # the effective date is the first day charged the learned amount, not the old 1.000 days
    assert line.effective_from == date(2026, 10, 1)


def test_piship_rows_without_an_order_day_are_ignored():
    rows = [(None, FLAT)] * 20
    assert fee_table.learn_piship_line_recent(rows) is None


# ------------------------------------------------------------------ with_piship_fee


def test_with_piship_fee_adds_a_fixed_component_from_the_effective_date_only():
    schedule = fee_table.seed_schedule(D("0.10"))
    out = fee_table.with_piship_fee(schedule, fee_table.PiShipLine(FLAT, START))
    before = out.formula_on(START - timedelta(days=1))
    after = out.formula_on(START)
    assert before is not None and after is not None
    assert FEE_PISHIP not in [c.code for c in before.components]
    piship = next(c for c in after.components if c.code == FEE_PISHIP)
    assert (piship.kind, piship.amount) == (FeeKind.FIXED, FLAT)
    assert after.fixed_per_order == INFRASTRUCTURE_FEE + FLAT
    assert before == schedule.formula_on(START - timedelta(days=1))


def test_with_piship_fee_is_applied_once_and_not_for_a_shop_without_a_line():
    schedule = fee_table.seed_schedule(D("0.10"))
    line = fee_table.PiShipLine(FLAT, START)
    once = fee_table.with_piship_fee(schedule, line)
    assert fee_table.with_piship_fee(once, line) == once
    assert fee_table.with_piship_fee(schedule, None) is schedule


def test_a_later_formula_version_carries_the_piship_component_too():
    first = shopee_vn_non_mall(D("0.10"), date(2026, 5, 23))
    second = FeeFormula(date(2026, 12, 1), first.components)
    out = fee_table.with_piship_fee(FeeSchedule((first, second)), fee_table.PiShipLine(FLAT, START))
    codes = {v.effective_from: [c.code for c in v.components] for v in out.versions}
    assert FEE_PISHIP not in codes[date(2026, 5, 23)]
    assert FEE_PISHIP in codes[START] and FEE_PISHIP in codes[date(2026, 12, 1)]


# ------------------------------------------------------------------ formula and end to end


def _fees(piship, day: datetime, n: int = 1):
    rules = read_rules(RULES)
    lines = to_shop_lines([_raw(n, ordered_at=day, paid_at=day)], CATALOG, rules, None)
    fees = build_fee_context([sl.product_id for sl in lines], CATALOG, None, None, piship)
    return dict(profit_pairs(lines, resolve_costs(lines, rules), fees)[0][1].fees or ())


def test_a_shop_without_piship_rows_gets_exactly_the_old_estimate():
    day = datetime(2026, 11, 10, 10)
    assert _fees(None, day) == _fees(None, day)
    fees = _fees(None, day)
    assert FEE_PISHIP not in fees
    # deal 90.000: 10,5 % fixed, 6 % payment on the order, 3.000 infrastructure
    assert fees == {
        "phi_co_dinh": D(9_450),
        "phi_xu_ly_giao_dich": D(5_400),
        "phi_ha_tang": D(3_000),
    }


def test_piship_is_added_per_order_from_the_effective_date_and_not_before():
    line = fee_table.PiShipLine(FLAT, START)
    after = _fees(line, datetime(2026, 11, 10, 10))
    before = _fees(line, datetime(2026, 10, 21, 10))
    assert after[FEE_PISHIP] == FLAT
    assert FEE_PISHIP not in before
    assert {k: v for k, v in after.items() if k != FEE_PISHIP} == _fees(
        None, datetime(2026, 11, 10, 10)
    )


def test_back_test_shape_flat_per_order_from_an_effective_date_matches_every_order():
    """Settled orders: 0 PiShip before 22/10, a flat 2.700 on each of 111 orders after it. The
    line learned from them estimates each of those orders' PiShip exactly."""
    settled = _orders(date(2026, 10, 15), 7, D(0)) + _orders(START, 111)
    line = fee_table.learn_piship_line_recent(settled)
    assert line == fee_table.PiShipLine(FLAT, START)
    sched = fee_table.with_piship_fee(fee_table.seed_schedule(D("0.105")), line)
    for day, actual in settled:
        formula = sched.formula_on(day)
        assert formula is not None
        estimate = sum((c.amount or D(0) for c in formula.components if c.code == FEE_PISHIP), D(0))
        assert estimate == (actual or D(0))


# ------------------------------------------------------------------ the item rate learner


def _item_rows(item: str, first: date, n: int, rate: str, base: int = 100_000):
    return [(first + timedelta(days=i), item, D(base) * D(rate), D(base)) for i in range(n)]


def test_an_item_with_enough_settled_orders_gets_its_own_rate():
    got = fee_table.learn_item_rates(_item_rows("a", date(2026, 11, 1), 12, "0.15"))
    assert got.rates == {"a": D("0.150")} and got.not_learned == {}


def test_an_item_with_under_10_orders_is_flagged_not_learned():
    rows = _item_rows("a", date(2026, 11, 1), 12, "0.15") + _item_rows(
        "b", date(2026, 11, 1), 9, "0.2"
    )
    got = fee_table.learn_item_rates(rows)
    assert "b" not in got.rates and got.not_learned == {"b": 9}


def test_the_newest_orders_weigh_most_when_a_rate_changes():
    rows = _item_rows("bag", date(2026, 10, 1), 40, "0.10") + _item_rows(
        "bag", date(2026, 11, 12), 20, "0.16"
    )
    plain = sum(f for _, _, f, _ in rows) / sum(b for _, _, _, b in rows)
    learned = fee_table.learn_item_rates(rows).rates["bag"]
    assert plain < D("0.14") and learned >= D("0.155")


def test_orders_older_than_the_window_do_not_count():
    old = _item_rows("a", date(2026, 1, 1), 30, "0.30")
    new = _item_rows("a", date(2026, 11, 1), 10, "0.10")
    assert fee_table.learn_item_rates(old + new).rates == {"a": D("0.100")}


def test_rate_choice_order_learned_beats_seed_hint_and_default():
    glove = fee_table.choose_fixed_fee_rate(None, "Găng tay cao su")
    assert (glove.rate, glove.source) == (D("0.15"), fee_table.SOURCE_SEED_NAME_HINT)
    learned = fee_table.choose_fixed_fee_rate(None, "Găng tay cao su", learned=D("0.16"))
    assert (learned.rate, learned.source) == (D("0.16"), fee_table.SOURCE_LEARNED_ITEM)
    default = fee_table.choose_fixed_fee_rate(None, "Món lạ")
    assert (default.rate, default.source) == (D("0.105"), fee_table.SOURCE_DEFAULT)


def test_a_database_row_still_beats_the_learned_rate():
    db = fee_table.seed_schedule(D("0.20"))
    ctx = build_fee_context(["p1"], Catalog(), {"p1": db}, None, None, {"p1": D("0.16")}, {"q": 3})
    formula = ctx.schedule("p1").formula_on(date(2026, 11, 10))
    assert formula is not None
    fixed = next(c for c in formula.components if c.code == "phi_co_dinh")
    assert fixed.rate == D("0.20")
    assert ctx.rate("p1").source == fee_table.SOURCE_LEARNED_ITEM
    assert ctx.not_learned_items == {"q": 3}


def test_the_stamp_is_unchanged_for_a_shop_with_nothing_learned_beyond_the_service_rate():
    assert fee_table.fee_stamp(None, None, {}) == "none"
    assert fee_table.fee_stamp(D("0.055"), None, {}) == "0.055"
    moved = fee_table.fee_stamp(D("0.055"), fee_table.PiShipLine(FLAT, START), {"a": D("0.15")})
    assert moved != "0.055" and moved.startswith("0.055;piship=2700@2026-10-22;items=")


def _learned_rate_of_line(promo_kind: str, source: str) -> Decimal:
    """Run ``loaders.item_fee_base`` on one line (deal 100_000 x2, voucher 10_000, discount 20_000,
    fee 19_000) and feed it to the learner, ten orders so the item is learned."""
    meta = sa.MetaData()
    line = sa.Table(
        "line",
        meta,
        *(sa.Column(c, sa.Numeric) for c in ("deal_price", "qty", "shop_voucher_share")),
        sa.Column("bundle_discount", sa.Numeric),
        sa.Column("promo_kind", sa.String),
        sa.Column("source", sa.String),
    )
    engine = sa.create_engine("sqlite://")
    meta.create_all(engine)
    with engine.begin() as conn:
        conn.execute(line.insert().values(deal_price=100_000, qty=2, shop_voucher_share=10_000))
        conn.execute(line.update().values(bundle_discount=20_000))
        conn.execute(line.update().values(promo_kind=promo_kind, source=source))
        base = Decimal(str(conn.execute(sa.select(loaders.item_fee_base(line.c))).scalar_one()))
    rows = [(date(2026, 11, 1) + timedelta(days=i), "i", D(19_000), base) for i in range(10)]
    return fee_table.learn_item_rates(rows).rates["i"]


def test_combo_in_price_line_fee_base_does_not_subtract_the_combo_again():
    # Connector combo: deal price already holds the combo, base = 200_000 - 10_000 = 190_000
    assert _learned_rate_of_line("bundle", "extension") == D("0.100")


def test_plain_line_fee_base_subtracts_voucher_and_combo_discount():
    # base = 200_000 - 10_000 - 20_000 = 170_000 -> 19_000 / 170_000 = 11.2 %, step 0.5 pt
    assert _learned_rate_of_line("bundle", "import") == D("0.110")
    assert _learned_rate_of_line("none", "extension") == D("0.110")
