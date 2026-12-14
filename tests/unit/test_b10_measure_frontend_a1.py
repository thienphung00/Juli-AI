"""B10-measure-frontend-a1: Đo lường shows a1's figures and the screen computes nothing.

Spend is the dashboard's campaign spend (registry ``cost_ads_campaign``, reconciled by
``measure.reconciled_spend``) over the card window, unknown when a day states no cost; ROAS, CPA,
AOV and the margin are the registry's ratios; a closed frozen card (D423) says so on the payload.
Made-up numbers.
"""

from __future__ import annotations

import inspect
import uuid
from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from sqlalchemy import update

from juli_backend.models.card_events import EVENT_EXECUTED, EVENT_VERIFIED
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.models.shopee_plans import ShopRecoChangeSet
from juli_backend.services.metrics.compute import ratio_value
from juli_backend.services.shopee_analytics import loaders
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_profit.ads_days import SOURCE_DAILY_REPORT, DayAds, TypeFigure
from juli_backend.services.shopee_recommendations import execution_state as es
from juli_backend.services.shopee_recommendations import measure, running, service
from tests.unit import test_p100_execution_state as p100
from tests.unit.test_shopee_reco_routes import NOW

shop = p100.shop
T0 = p100.T0
START = date(2026, 11, 10)
N = 3
SHOP = uuid.uuid4()


def _card(campaign: str = "c1") -> dict:
    ads = {
        "days": 30,
        "profit_per_order": 50_000,
        "spend": {"now": 3_000_000, "after": 4_500_000},
        "orders": {"now": 90, "after": 135},
        "gmv": {"now": 13_500_000, "after": 20_250_000},
    }
    return {"id": "card-1", "change_kind": "ads_budget", "scope": {"campaign_key": campaign},
            "result": {"option": {"ads": ads}}}  # fmt: skip


def _row(day: date, campaign: str, cost: float | None) -> SimpleNamespace:
    extra = {"direct_order": 2, "direct_gmv": 400_000, "ad_type": "product"}
    if cost is not None:
        extra["cost"] = cost
    return SimpleNamespace(
        segment=campaign, day=day, order_type="placed", impressions=100, clicks=10, extra=extra
    )


def _patch_sources(monkeypatch, rows: list, day_total: float) -> None:
    """The stored campaign rows and the dashboard's ONE day total (its product class)."""

    class Repo:
        def __init__(self, _session) -> None:
            pass

        async def window(self, *_a, **_k):
            return rows

    async def cancel(*_a, **_k):
        return None

    async def ad_days(_session, _shop, window):
        out = {}
        d = window.start
        while d <= window.end:
            total = D(str(day_total))
            out[d] = DayAds(
                spend=total, gmv=D(0), orders=D(0), source=SOURCE_DAILY_REPORT,
                by_type={"product": TypeFigure(spend=total)},
            )  # fmt: skip
            d += timedelta(days=1)
        return out

    monkeypatch.setattr(measure, "PlatformDailyMetricsRepo", Repo)
    monkeypatch.setattr(loaders, "load_cancel_rate", cancel)
    monkeypatch.setattr(loaders, "load_ad_days", ad_days)


def _window_days() -> list[date]:
    return [START + timedelta(days=i) for i in range(N)]


async def test_do_luong_spend_is_the_dashboards_campaign_spend_over_the_card_window(monkeypatch):
    # c1 states 100.000/day and c2 50.000/day; the dashboard's product total is 180.000/day
    rows = [_row(d, c, cost) for d in _window_days() for c, cost in (("c1", 100e3), ("c2", 50e3))]
    _patch_sources(monkeypatch, rows, 180_000)

    (got,) = await running._ads_actuals(None, SHOP, [_card()], start=START, n=N)

    # the dashboard's reader: cost_ads_campaign (measure.reconciled_spend) summed over the window
    spend = {(r.segment, r.day): D(str(r.extra["cost"])) for r in rows}
    classes = {(r.segment, r.day): "product" for r in rows}
    reconciled = await measure.reconciled_spend(
        None, SHOP, spend, classes, START, START + timedelta(days=N)
    )
    dashboard = sum(
        float(v) for (k, d), v in reconciled.items() if k == "c1" and d < START + timedelta(days=N)
    )
    assert dashboard == pytest.approx(3 * 120_000)  # 180.000 × 100/150 per day
    assert got["metrics"]["spend"]["thuc_te"] == pytest.approx(dashboard)


async def test_a_day_with_no_stated_cost_makes_the_spend_unknown_never_zero(monkeypatch):
    rows = [_row(d, "c1", None if d == START else 100e3) for d in _window_days()]
    _patch_sources(monkeypatch, rows, 100_000)

    (got,) = await running._ads_actuals(None, SHOP, [_card()], start=START, n=N)

    m = got["metrics"]
    assert m["spend"]["thuc_te"] is None
    assert m["cpa"]["thuc_te"] is None and m["roas"]["thuc_te"] is None
    assert m["profit"]["thuc_te"] is None
    assert m["orders"]["thuc_te"] == pytest.approx(6)  # the counts stay


def _days(n: int, spend: float, orders: float, gmv: float):
    return {START + timedelta(days=i): running.AdDayFig(spend, orders, gmv) for i in range(n)}


def test_ads_roas_is_the_registry_direct_roas_and_none_without_spend():
    got = running.build_ads_actual(
        _days(10, 150_000, 4, 600_000), _card(), start=START, n=30, current_profit_per_order=None
    )
    m = got["metrics"]["roas"]
    assert m["thuc_te"] == float(rr.roas_direct(6_000_000.0, 1_500_000.0))
    assert m["du_kien"] == float(rr.roas_direct(20_250_000 / 3, 4_500_000 / 3))
    free = running.build_ads_actual(
        _days(10, 0, 4, 600_000), _card(), start=START, n=30, current_profit_per_order=None
    )
    assert free["metrics"]["roas"]["thuc_te"] is None  # no spend: a dash, never a ratio


def test_ads_cpa_is_the_registry_cpa():
    got = running.build_ads_actual(
        _days(3, 100_000, 1, 300_000), _card(), start=START, n=30, current_profit_per_order=None
    )
    want = ratio_value("cpa", cost_ads=D("300000.0"), ads_orders=D("3.0"))
    assert got["metrics"]["cpa"]["thuc_te"] == float(want)
    none = running.build_ads_actual(
        _days(3, 100_000, 0, 0), _card(), start=START, n=30, current_profit_per_order=None
    )
    assert none["metrics"]["cpa"]["thuc_te"] is None
    assert "spend / orders" not in inspect.getsource(running.build_ads_actual)


def test_totals_aov_and_margin_are_the_registry_ratios():
    day = running.Day(gmv=1_000_000, orders=3, profit=123_456, net=1_000_000)
    got = running.totals({START: day}, [START])
    assert got["aov"] == float(rr.aov(1_000_000, 3))
    # profit here is after ads (decision #39): registry ``margin`` (Biên lợi nhuận), in points
    assert got["margin_pct"] == rr.margin_points(123_456, 1_000_000, metric="margin") == 12.3
    zero = running.totals({START: running.Day(0, 0, 0.0, 0.0)}, [START])
    assert zero["aov"] is None and zero["margin_pct"] is None


# ----------------------------------------------------------------------- D423: frozen on the wire


async def _set(
    session, shop_id, card_ids: list[str], *, status: str, result: dict, product: str = "1001"
) -> None:
    session.add(
        ShopRecoChangeSet(
            id=uuid.uuid4(), shop_id=shop_id, scope="product", product_id=product,
            executed_on=T0.date(), started_at=T0, card_ids=card_ids, window_days=7,
            window_source="auto", status=status, with_shop_wide=False, predicted={},
            result=result, created_at=T0, updated_at=T0,
        )
    )  # fmt: skip
    await session.flush()


FINAL = {"final": True, "label": "Đã đo 7/7 ngày", "days_measured": 7, "days": 7,
         "metrics": {"gmv": {"thuc_te": 1_234_567.0, "hien_tai": 1_000_000.0,
                             "delta": 234_567.0, "delta_pct": 23.4567}}}  # fmt: skip


async def test_measurement_states_say_which_sets_are_frozen(session, shop):
    seeded, _ids = shop
    done, running_card = str(uuid.uuid4()), str(uuid.uuid4())
    await _set(session, seeded.shop_id, [done], status="done", result={"actual": FINAL})
    await _set(
        session, seeded.shop_id, [running_card], status="measuring",
        result={"actual": {**FINAL, "final": False}}, product="1002",
    )  # fmt: skip
    out = await service.measurement_states(
        session, seeded.shop_id, [uuid.UUID(done), uuid.UUID(running_card)]
    )
    assert out[done]["frozen"] is True
    assert out[running_card]["frozen"] is False


async def test_the_do_luong_row_carries_frozen_and_the_stored_figures(session, shop):
    seeded, ids = shop
    card_id = ids[1]
    await p100._approve(session, seeded, card_id)
    await p100._event(
        session, seeded.shop_id, card_id, EVENT_EXECUTED, T0,
        {"change": {"change_kind": "roas_target"}},
    )  # fmt: skip
    await p100._event(session, seeded.shop_id, card_id, EVENT_VERIFIED, T0 + timedelta(hours=4), {})
    await session.commit()
    await session.execute(
        update(ShopProposal).where(ShopProposal.id == card_id).values(status="executed")
    )
    await _set(session, seeded.shop_id, [str(card_id)], status="done", result={"actual": FINAL})
    await session.commit()

    out = await es.measurement_states(session, seeded.shop_id, now=NOW)
    (row,) = [c for c in out["cards"] if c["card_id"] == str(card_id)]
    assert row["frozen"] is True
    assert row["actual"]["metrics"]["gmv"]["thuc_te"] == 1_234_567.0


async def _payload_after_new_rows(session, *, final: bool) -> tuple[dict, dict, bool]:
    """A DONE set with a figure, an ads figure and a verdict; then the stored rows change (the
    readers return other figures) and both the reread and the refresh run. Returns the card's
    measurement payload before and after, and ``frozen``."""
    from datetime import timedelta
    from unittest import mock

    from juli_backend.services.shopee_recommendations import verification
    from tests.unit.test_b1203_reread_closed import FINAL as D_FINAL
    from tests.unit.test_b1203_reread_closed import _closed
    from tests.unit.test_shopee_reco_learning import NOW as LEARN_NOW

    stored = {**D_FINAL, "final": final}
    sid, [cs] = await _closed(session, "done", actual=stored)
    # read from the card's confirmed start (Q139: a reading from another day is withdrawn even
    # when frozen, so the freeze is proven on a clean reading)
    start = (await verification.set_starts(session, sid, [cs]))[cs.id].start
    window = {"from": (start + timedelta(days=1)).isoformat()}
    cs.result = {**cs.result, "measurement": {**cs.result.get("measurement", {}), "window": window}}
    ads = {"kind": "ads", "card_id": str(cs.card_ids[0]), "final": final,
           "label": "Đã đo 3/3 ngày", "metrics": {"spend": {"thuc_te": 100.0}}}  # fmt: skip
    cs.result = {**cs.result, "ads_actual": [ads]}
    await session.flush()
    card = uuid.UUID(str(cs.card_ids[0]))
    before = (await service.measurement_states(session, sid, [card]))[str(card)]
    other = {**stored, "metrics": {"profit": {"thuc_te": 999.0, "hien_tai": 1.0}}, "label": "new",
             "verdict": {"key": "duoi_khoang", "label": "new"}}  # fmt: skip
    new_ads = [{"kind": "ads", "card_id": str(card), "final": True, "label": "new",
                "metrics": {"spend": {"thuc_te": 555.0}}}]  # fmt: skip
    with (
        mock.patch.object(running, "actual_for", mock.AsyncMock(return_value=other)),
        mock.patch.object(running, "_ads_actuals", mock.AsyncMock(return_value=new_ads)),
        mock.patch.object(running, "_is_stale", lambda _cs: not running.is_frozen(_cs)),
    ):
        await running.reread_closed(session, sid, LEARN_NOW)
        grouping = await running.regroup(session, sid, LEARN_NOW)
        await running.refresh_actuals(session, sid, LEARN_NOW, grouping)
    after = (await service.measurement_states(session, sid, [card]))[str(card)]
    return before, after, bool(after["frozen"])


async def test_a_frozen_cards_payload_is_unchanged_after_new_rows_reread_and_refresh(session):
    before, after, frozen = await _payload_after_new_rows(session, final=True)
    assert frozen is True
    for key in ("actual", "ads_actual", "label", "state"):
        assert after[key] == before[key], key
    assert after["actual"]["verdict"] == before["actual"]["verdict"]


async def test_control_an_unfrozen_closed_card_does_take_the_new_rows(session):
    """The guard above must be able to fail: without the freeze the same rows do land."""
    before, after, frozen = await _payload_after_new_rows(session, final=False)
    assert frozen is False
    assert after["ads_actual"] != before["ads_actual"]
    assert after["actual"]["metrics"] != before["actual"]["metrics"]
