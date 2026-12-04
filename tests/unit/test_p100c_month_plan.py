"""P100 canvas: Kế hoạch's month figures come from ONE function -- Tổng quan's plan block and the
Kế hoạch "Đang chạy" total are the same numbers; "Nếu áp dụng nháp" adds the draft. Running =
executed plans only; goals are baseline + the cards' Δ on their days inside the month. Synthetic
reco shop only (SQLite, invented figures)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import select

from juli_backend.models.shopee_plans import PLAN_DRAFT, PLAN_EXECUTED, ShopRecoPlan
from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.shopee_analytics import materialize
from juli_backend.services.shopee_analytics.shared import shop_profit_of
from juli_backend.services.shopee_analytics.windows import Window
from juli_backend.services.shopee_builder import specs as sp
from juli_backend.services.shopee_recommendations import fill_queue_port, month_plan, plans
from juli_backend.services.shopee_recommendations.loader import load_env
from juli_backend.services.shopee_recommendations.plan_aggregate import HORIZON_DAYS
from tests.support.shopee_analytics import _line
from tests.support.shopee_reco import AS_OF, seed_reco_shop
from tests.unit.test_p99_one_base import ITEM, _save_and_plan
from tests.unit.test_shopee_reco_plan import _USER_IDS, NOW, _actor

pytestmark = pytest.mark.usefixtures("ungated_profit")


@pytest.fixture
async def shop(session):
    seeded = await seed_reco_shop(session)
    await materialize.backfill_shop(session, seeded.shop_id)
    await session.commit()
    _USER_IDS[seeded.shop_id] = seeded.user.id
    return seeded, await load_env(session, seeded.shop_id, as_of=AS_OF)


def _voucher(start: date, days: int, value: int = 20_000):
    return sp.VoucherSpec(
        kind="voucher", scope="product", item_ids=[ITEM], discount_type="amount", value=value,
        min_spend=60_000, usage_limit=50, start=start, end=start + timedelta(days=days - 1),
    )  # fmt: skip


async def _executed_plan_and_draft(session, seeded, monkeypatch):
    async def spy(_session, **kw):
        return None

    monkeypatch.setattr(fill_queue_port, "enqueue_for_approval", spy)
    # the running card starts mid-month (15 Oct, 10 days); the draft card is 20 Oct, 5 days
    await _save_and_plan(session, seeded, _voucher(date(2026, 10, 15), 10))
    await plans.confirm(
        session, seeded.shop_id, actor=_actor(seeded), now=NOW, acknowledge_breaches=True
    )
    plan = await session.scalar(select(ShopRecoPlan).where(ShopRecoPlan.status != PLAN_DRAFT))
    plan.status = PLAN_EXECUTED
    await session.commit()
    await _save_and_plan(session, seeded, _voucher(date(2026, 10, 20), 5, value=30_000))


async def test_running_is_executed_plans_only_and_draft_adds_on_top(session, shop, monkeypatch):
    seeded, _ = shop
    await _executed_plan_and_draft(session, seeded, monkeypatch)
    both = await month_plan.month_plans(session, seeded.shop_id, now=NOW, anchor=AS_OF)
    run, with_draft = both["running"], both["running+draft"]
    assert run["cards"] == 1 and with_draft["cards"] == 2
    assert run["month"] == "2026-10" and run["days_in_month"] == 31 and run["day"] == 7
    assert run["goal_gmv"] == pytest.approx(run["baseline_gmv"] + run["uplift_gmv"])
    assert with_draft["baseline_gmv"] == run["baseline_gmv"]
    assert with_draft["uplift_gmv"] != run["uplift_gmv"]
    assert with_draft["goal_gmv"] == pytest.approx(
        with_draft["baseline_gmv"] + with_draft["uplift_gmv"]
    )
    assert run["mtd_gmv"] == with_draft["mtd_gmv"] and run["mtd_gmv"] > 0


async def test_a_confirmed_plan_does_not_run_and_no_running_card_means_no_goal(
    session, shop, monkeypatch
):
    seeded, _ = shop

    async def spy(_session, **kw):
        return None

    monkeypatch.setattr(fill_queue_port, "enqueue_for_approval", spy)
    await _save_and_plan(session, seeded, _voucher(date(2026, 10, 15), 10))
    out = await month_plan.month_plans(session, seeded.shop_id, now=NOW, anchor=AS_OF)
    assert out["running"]["cards"] == 0 and out["running"]["goal_gmv"] is None
    assert out["running"]["goal_profit"] is None and out["running"]["uplift_gmv"] == 0
    assert out["running+draft"]["cards"] == 1 and out["running+draft"]["goal_gmv"] is not None
    await plans.confirm(
        session, seeded.shop_id, actor=_actor(seeded), now=NOW, acknowledge_breaches=True
    )  # confirmed: still not running
    again = await month_plan.month_plan(
        session, seeded.shop_id, scope="running", now=NOW, anchor=AS_OF
    )
    assert again["cards"] == 0 and again["goal_gmv"] is None


async def test_ke_hoach_running_goal_is_the_baseline_when_no_plan_runs(session, shop, monkeypatch):
    """Kế hoạch's bars once drew nothing ("Đang chạy — → 12,92 tr"): with no executed plan the
    running goal is the baseline level. Tổng quan / the exports keep ``None`` (no goal to show)."""
    seeded, _ = shop

    async def spy(_session, **kw):
        return None

    monkeypatch.setattr(fill_queue_port, "enqueue_for_approval", spy)
    await _save_and_plan(session, seeded, _voucher(date(2026, 10, 15), 10))
    screen = await month_plan.plan_with_month(session, seeded.shop_id, now=NOW, audience="seller")
    run = screen["month"]["running"]
    assert run["cards"] == 0 and run["baseline_gmv"] is not None
    assert run["goal_gmv"] == run["baseline_gmv"] and run["goal_profit"] == run["baseline_profit"]
    assert (
        screen["month"]["with_draft"]["goal_gmv"] > run["goal_gmv"]
    )  # the draft still adds on top
    plain = await month_plan.month_plan(
        session, seeded.shop_id, scope="running", now=NOW, anchor=AS_OF
    )
    assert plain["goal_gmv"] is None  # Tổng quan / exports: nothing runs, no goal


async def test_a_card_counts_only_its_days_inside_the_month():
    card = {
        "result": {
            "own": {
                "dates": {"from": "2026-10-28", "to": "2026-11-06"},
                "days": 10,
                "delta": {"p50": {"dgmv": 1000.0, "dprofit": 100.0}},
            }
        }
    }
    gmv, profit, n = month_plan.uplift_in_month([card], date(2026, 10, 1), date(2026, 10, 31))
    assert (gmv, profit, n) == (400.0, 40.0, 1)  # 4 of its 10 days are in October
    assert month_plan.uplift_in_month([card], date(2026, 12, 1), date(2026, 12, 31)) == (0, 0, 0)


async def test_tong_quan_and_the_ke_hoach_total_come_from_the_same_function(
    session, shop, monkeypatch
):
    from juli_backend.services.shopee_analytics import channel_split as cs

    seeded, _ = shop
    await _executed_plan_and_draft(session, seeded, monkeypatch)
    first, last = date(2026, 10, 1), date(2026, 10, 31)
    rng = await month_plan.range_plan(
        session, seeded.shop_id, first, last, scope="running", now=NOW, actual_to=AS_OF
    )
    screen = await month_plan.plan_with_month(session, seeded.shop_id, now=NOW, audience="seller")
    running = screen["month"]["running"]
    assert rng["goal_gmv"] == running["goal_gmv"] and rng["goal_gmv"] is not None
    assert rng["actual_profit"] == running["mtd_profit"]
    block = cs.plan_block_of(rng)
    assert block["gmv"]["goal"] == running["goal_gmv"] and block["days"] == 31
    assert screen["month"]["with_draft"]["cards"] == 2
    assert screen["month"]["with_draft"]["goal_gmv"] != running["goal_gmv"]


async def test_range_plan_sums_baseline_per_day_and_the_uplift_on_the_days_in_range(
    session, shop, monkeypatch
):
    seeded, _ = shop
    await _executed_plan_and_draft(session, seeded, monkeypatch)  # card: 15-24 Oct
    week = await month_plan.range_plan(
        session, seeded.shop_id, date(2026, 10, 1), date(2026, 10, 7), scope="running", now=NOW,
        actual_to=AS_OF,
    )  # fmt: skip
    assert week["days"] == 7 and week["cards"] == 0 and week["goal_gmv"] is None  # card not in it
    month = await month_plan.range_plan(
        session, seeded.shop_id, date(2026, 10, 1), date(2026, 10, 31), scope="running", now=NOW,
        actual_to=AS_OF,
    )  # fmt: skip
    ten = await month_plan.range_plan(
        session, seeded.shop_id, date(2026, 10, 15), date(2026, 10, 24), scope="running", now=NOW,
    )  # fmt: skip
    assert ten["uplift_gmv"] == month["uplift_gmv"]  # all of the card's days are inside both
    assert ten["baseline_gmv"] * 31 == pytest.approx(month["baseline_gmv"] * 10)
    assert ten["goal_gmv"] == pytest.approx(ten["baseline_gmv"] + ten["uplift_gmv"])


async def test_today_marker_only_when_the_range_includes_today_and_ahead_is_pro_rated(
    session, shop, monkeypatch
):
    seeded, _ = shop
    await _executed_plan_and_draft(session, seeded, monkeypatch)
    today = NOW.date()
    past = await month_plan.range_plan(
        session, seeded.shop_id, date(2026, 10, 1), date(2026, 10, 31), scope="running", now=NOW,
        actual_to=AS_OF,
    )  # fmt: skip
    if date(2026, 10, 1) <= today <= date(2026, 10, 31):
        assert past["today_marker"] == pytest.approx(past["day"] / 31)
    else:
        assert past["today_marker"] is None and past["day"] == 31
    gone = await month_plan.range_plan(
        session, seeded.shop_id, date(2026, 9, 1), date(2026, 9, 30), scope="running", now=NOW,
        actual_to=date(2026, 9, 30),
    )  # fmt: skip
    assert gone["today_marker"] is None and gone["day"] == 30
    assert gone["ahead_gmv"] is None or gone["ahead_gmv"] == (
        gone["actual_gmv"] >= gone["goal_gmv"]
    )


def _card(product, dgmv, dprofit, frm="2026-10-10", to="2026-10-19", days=10):
    return {
        "product_id": product,
        "result": {
            "own": {
                "dates": {"from": frm, "to": to},
                "days": days,
                "delta": {"p50": {"dgmv": dgmv, "dprofit": dprofit}},
            }
        },
    }


def test_product_uplifts_plus_shop_wide_uplift_make_the_shop_uplift():
    cards = [_card("A", 1000.0, 100.0), _card("B", 500.0, 50.0), _card(None, 200.0, 20.0)]
    first, last = date(2026, 10, 1), date(2026, 10, 31)
    shop = month_plan.uplift_in_month(month_plan.cards_of_product(cards, None), first, last)
    a = month_plan.uplift_in_month(month_plan.cards_of_product(cards, "A"), first, last)
    b = month_plan.uplift_in_month(month_plan.cards_of_product(cards, "B"), first, last)
    wide = month_plan.uplift_in_month([c for c in cards if c["product_id"] is None], first, last)
    assert a[:2] == (1000.0, 100.0) and b[:2] == (500.0, 50.0)  # no shop-wide card in a product
    assert shop[0] == pytest.approx(a[0] + b[0] + wide[0]) and shop[2] == 3
    assert shop[1] == pytest.approx(a[1] + b[1] + wide[1])


async def test_range_plan_at_product_level_counts_only_that_products_cards(
    session, shop, monkeypatch
):
    seeded, _ = shop
    await _executed_plan_and_draft(session, seeded, monkeypatch)  # one running card on ITEM
    first, last = date(2026, 10, 1), date(2026, 10, 31)
    whole = await month_plan.range_plan(
        session, seeded.shop_id, first, last, scope="running", now=NOW, actual_to=AS_OF
    )
    mine = await month_plan.range_plan(
        session, seeded.shop_id, first, last, scope="running", now=NOW, actual_to=AS_OF,
        product_id=ITEM,
    )  # fmt: skip
    other = await month_plan.range_plan(
        session, seeded.shop_id, first, last, scope="running", now=NOW, actual_to=AS_OF,
        product_id="not-this-one",
    )  # fmt: skip
    assert mine["product_id"] == ITEM and mine["cards"] == 1
    assert mine["uplift_gmv"] == whole["uplift_gmv"]  # the only card is this product's
    assert other["cards"] == 0 and other["uplift_gmv"] == 0 and other["goal_gmv"] is None
    assert mine["actual_gmv"] is not None and mine["actual_gmv"] <= whole["actual_gmv"]


async def test_running_range_is_the_span_of_the_running_cards(session, shop, monkeypatch):
    seeded, _ = shop
    assert await month_plan.running_range(session, seeded.shop_id, now=NOW) is None  # none running
    await _executed_plan_and_draft(session, seeded, monkeypatch)  # running 15-24 Oct; draft 20-24
    span = (date(2026, 10, 15), date(2026, 10, 24))
    assert await month_plan.running_range(session, seeded.shop_id, now=NOW) == span
    assert await month_plan.running_range(session, seeded.shop_id, ITEM, now=NOW) == span
    assert await month_plan.running_range(session, seeded.shop_id, "other", now=NOW) is None


async def test_period_plan_falls_back_to_30_days_without_a_usable_span(session, shop, monkeypatch):
    from juli_backend.services.shopee_analytics import channel_split as cs

    seeded, _ = shop
    await _executed_plan_and_draft(session, seeded, monkeypatch)
    # the span starts after the newest data day (AS_OF): the 30-day window answers instead
    out = await cs.channel_split(session, seeded.shop_id, period="plan", as_of=AS_OF)
    assert out["days"] == 30 and out["plan_range"] == {"from": "2026-10-15", "to": "2026-10-24"}
    nope = await cs.channel_split(
        session, seeded.shop_id, period="plan", as_of=AS_OF, product_id="other"
    )
    assert nope["plan_range"] is None and nope["days"] == 30


async def test_ke_hoach_shows_the_running_totals_when_the_draft_is_empty(
    session, shop, monkeypatch
):
    """An executed plan and NO draft: Kế hoạch's "Đang chạy" and "Nếu áp dụng nháp" are both the
    running total (the one Tổng quan shows), never empty."""
    seeded, _ = shop

    async def spy(_session, **kw):
        return None

    monkeypatch.setattr(fill_queue_port, "enqueue_for_approval", spy)
    await _save_and_plan(session, seeded, _voucher(date(2026, 10, 15), 10))
    await plans.confirm(
        session, seeded.shop_id, actor=_actor(seeded), now=NOW, acknowledge_breaches=True
    )
    plan = await session.scalar(select(ShopRecoPlan).where(ShopRecoPlan.status != PLAN_DRAFT))
    plan.status = PLAN_EXECUTED
    await session.commit()
    screen = await month_plan.plan_with_month(session, seeded.shop_id, now=NOW, audience="seller")
    run, with_draft = screen["month"]["running"], screen["month"]["with_draft"]
    assert run["goal_gmv"] is not None and run["goal_profit"] is not None
    assert with_draft["goal_gmv"] == run["goal_gmv"]
    assert with_draft["goal_profit"] == run["goal_profit"]


async def test_ke_hoach_month_follows_the_running_cards_when_the_data_month_has_none(
    session, shop, monkeypatch
):
    """The running plan's days all fall after the data's month: the month bars show the month of
    the running cards, so "Đang chạy" is never empty while Tổng quan shows the plan."""
    seeded, _ = shop

    async def spy(_session, **kw):
        return None

    monkeypatch.setattr(fill_queue_port, "enqueue_for_approval", spy)
    await _save_and_plan(session, seeded, _voucher(date(2026, 11, 5), 10))
    await plans.confirm(
        session, seeded.shop_id, actor=_actor(seeded), now=NOW, acknowledge_breaches=True
    )
    plan = await session.scalar(select(ShopRecoPlan).where(ShopRecoPlan.status != PLAN_DRAFT))
    plan.status = PLAN_EXECUTED
    await session.commit()
    screen = await month_plan.plan_with_month(session, seeded.shop_id, now=NOW, audience="seller")
    run = screen["month"]["running"]
    assert run["month"] == "2026-11" and run["cards"] == 1
    assert screen["month"]["with_draft"]["goal_gmv"] == run["goal_gmv"]


# ---- F8.5: executed cards outside any plan count in the running goal ---------------------------


def _set(card_ids, start, window_days, product_id=None):
    from datetime import datetime

    from juli_backend.models.shopee_plans import ShopRecoChangeSet

    return ShopRecoChangeSet(
        card_ids=card_ids,
        started_at=datetime.combine(start, datetime.min.time()),
        window_days=window_days,
        product_id=product_id,
    )


def _forecast(dgmv, dprofit, days):
    return {
        "metrics": {
            "gmv": {"delta": dgmv, "days": days},
            "profit": {"delta": dprofit, "days": days},
        }
    }


def test_unplanned_cards_become_blocks_from_their_stored_forecast_delta():
    sets = [_set(["a"], date(2026, 10, 28), 10), _set(["b"], date(2026, 10, 1), 7)]
    cards = {
        "a": {"forecast": _forecast(1000.0, 100.0, 10)},
        "b": {"forecast": _forecast(None, None, 7)},
    }
    blocks = month_plan.unplanned_blocks(sets, cards)
    assert [b["card_id"] for b in blocks] == ["a"]  # no stored Δ: left out, never 0
    gmv, profit, n = month_plan.uplift_in_month(blocks, date(2026, 10, 1), date(2026, 10, 31))
    assert (gmv, profit, n) == (400.0, 40.0, 1)  # 4 of its 10 days are in October


async def test_a_shop_with_only_unplanned_executed_cards_gets_a_goal(session, shop, monkeypatch):
    seeded, _ = shop
    blocks = month_plan.unplanned_blocks(
        [_set(["x"], date(2026, 10, 3), 5)], {"x": {"forecast": _forecast(500.0, 50.0, 5)}}
    )

    async def fake(_session, _shop_id):
        return blocks

    run = await month_plan.month_plan(
        session, seeded.shop_id, scope="running", now=NOW, anchor=AS_OF
    )
    assert run["cards"] == 0 and run["goal_gmv"] is None  # before: an empty bar
    monkeypatch.setattr(month_plan, "_unplanned_blocks", fake)
    run = await month_plan.month_plan(
        session, seeded.shop_id, scope="running", now=NOW, anchor=AS_OF
    )
    assert run["cards"] == 1
    assert run["uplift_gmv"] == pytest.approx(500.0)
    # the seed holds 7 days: the 30 days before the card are not all stored, so no baseline and
    # no goal (a 7-day sum is never shown as a 30-day level)
    assert run["baseline_gmv"] is None and run["goal_gmv"] is None
    assert run["goal_profit"] is None and run["baseline_profit"] is None


async def test_a_short_history_gives_no_shop_level(session, shop):
    seeded, _ = shop
    assert await month_plan._shop_level(session, seeded.shop_id, AS_OF + timedelta(days=1)) is None


async def _thirty_day_shop(session, seeded, *, skip: date | None, earlier: bool = False):
    """Order lines for every day of the 30 days before ``AS_OF + 1`` (except ``skip``); ``earlier``
    adds one line the day before that window. Returns the window's first day."""
    first = AS_OF - timedelta(days=HORIZON_DAYS - 1)
    have = set(
        (await session.execute(select(ShopeeOrderLine.day).where(
            ShopeeOrderLine.shop_id == seeded.shop_id))).scalars()
    )  # fmt: skip
    days = [first + timedelta(days=i) for i in range(HORIZON_DAYS)]
    if earlier:
        days.append(first - timedelta(days=1))
    for i, day in enumerate(d for d in days if d != skip and d not in have):
        session.add(_line(seeded.shop_id, 5000 + i, day, "G1", deal=90_000))
    if skip is not None:
        assert skip not in have  # the empty day is empty in the seed too
    await session.flush()
    await materialize.backfill_shop(session, seeded.shop_id)
    await session.commit()
    return first


async def _level_before_change(session, shop_id):
    """The pre-change computation of the shop's level (no baseline guard)."""
    window = Window(AS_OF - timedelta(days=HORIZON_DAYS - 1), AS_OF)
    view = await month_plan._view_of(session, shop_id, window)
    return view, view.shop_gmv, shop_profit_of(view).profit


async def test_a_full_30_day_shop_keeps_its_shop_level_figures(session, shop):
    seeded, _ = shop
    await _thirty_day_shop(session, seeded, skip=None)
    view, gmv, profit = await _level_before_change(session, seeded.shop_id)
    assert len(view.data.data_days) == HORIZON_DAYS and gmv is not None
    level = await month_plan._shop_level(session, seeded.shop_id, AS_OF + timedelta(days=1))
    assert level is not None
    assert level["gmv_30d"] == pytest.approx(float(gmv))
    assert level["profit_30d"] == (None if profit is None else pytest.approx(float(profit)))


async def test_a_30_day_shop_with_one_empty_day_still_has_its_figure(session, shop):
    seeded, _ = shop
    empty = AS_OF - timedelta(days=22)  # 15 Sep: no orders, no daily row, mid-window
    await _thirty_day_shop(session, seeded, skip=empty)
    view, gmv, _profit = await _level_before_change(session, seeded.shop_id)
    assert len(view.data.data_days) == HORIZON_DAYS - 1 and empty not in view.data.data_days
    level = await month_plan._shop_level(session, seeded.shop_id, AS_OF + timedelta(days=1))
    assert level is not None and level["gmv_30d"] == pytest.approx(float(gmv))


async def test_an_empty_first_day_of_the_window_counts_when_history_starts_earlier(session, shop):
    seeded, _ = shop
    first = await _thirty_day_shop(session, seeded, skip=AS_OF - timedelta(days=29), earlier=True)
    assert first == AS_OF - timedelta(days=29)
    level = await month_plan._shop_level(session, seeded.shop_id, AS_OF + timedelta(days=1))
    assert level is not None and level["gmv_30d"] is not None


async def test_a_product_level_with_a_short_history_is_unchanged(session, shop):
    seeded, _ = shop  # 14 days of history: the product level still shows its (short) figures
    before = AS_OF + timedelta(days=1)
    window = Window(AS_OF - timedelta(days=HORIZON_DAYS - 1), AS_OF)
    view = await month_plan._view_of(session, seeded.shop_id, window)
    assert len(view.data.data_days) < HORIZON_DAYS
    gmv, profit = await month_plan._product_figures(session, seeded.shop_id, view, window, ITEM)
    level = await month_plan._product_level(session, seeded.shop_id, ITEM, None, before)
    assert level is not None and gmv is not None
    assert level["gmv_30d"] == pytest.approx(float(gmv))
    assert level["profit_30d"] == (None if profit is None else pytest.approx(float(profit)))


async def test_a_plan_without_a_frozen_today_takes_the_30_days_before_the_plan(
    session, shop, monkeypatch
):
    seeded, _ = shop
    await _executed_plan_and_draft(session, seeded, monkeypatch)
    real_get_plan = plans.get_plan

    async def no_today(*a, **kw):
        out = await real_get_plan(*a, **kw)
        out["aggregate"] = {k: v for k, v in (out.get("aggregate") or {}).items() if k != "today"}
        return out

    seen: list[date] = []

    async def level(_session, _shop_id, before):
        seen.append(before)
        return {"gmv_30d": 3000.0, "profit_30d": 300.0}

    monkeypatch.setattr(plans, "get_plan", no_today)
    monkeypatch.setattr(month_plan, "_shop_level", level)
    run = await month_plan.month_plan(
        session, seeded.shop_id, scope="running", now=NOW, anchor=AS_OF
    )
    assert seen and seen[0] == plans.plan_today(NOW)  # the plan's confirm day
    assert run["baseline_gmv"] == pytest.approx(3000.0 / 30 * 31)
    assert run["goal_gmv"] == pytest.approx(run["baseline_gmv"] + run["uplift_gmv"])

    async def none(_session, _shop_id, before):
        return None

    monkeypatch.setattr(month_plan, "_shop_level", none)  # real-shop shape: no history before
    run = await month_plan.month_plan(
        session, seeded.shop_id, scope="running", now=NOW, anchor=AS_OF
    )
    assert run["cards"] == 1 and run["baseline_gmv"] is None
    assert run["goal_gmv"] is None and run["goal_profit"] is None
