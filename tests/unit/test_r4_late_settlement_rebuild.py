"""Tag 4 (owner #134): a stored day never stays stale after a late settlement. Synthetic data.

Prod 30/11: a Shopee settlement for an order of an older day arrived with ``period`` = the
capture day; ``after_ingest`` rebuilt only that day, so the order's day kept its old profit.
Two paths make a day stale, both covered here:

1. the order's own day (its settlement, a status change, an affiliate line): the hook rebuilds
   the ORDER DAYS of every order the post wrote, beside the payload period;
2. a settlement moves the shop's learned phí dịch vụ rate (``loaders.service_rate``), which every
   unsettled order's fee estimate uses, on every day: a day built with an older rate is stamped
   (``detail.fee_rate``) and rebuilt by the hook and by the daily ``rebuild_outdated``.

Days past the hook's cap are marked outdated (healed by the daily rebuild); the nightly Shopee
rebuild of the last 14 days is the backstop (:mod:`shopee_analytics.nightly`).
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.models.shopee_profit import ShopeeOrderIncome
from juli_backend.services import ingest as svc
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.shopee_analytics import loaders, materialize, nightly, service
from juli_backend.services.shopee_analytics.shared import shop_profit_raw
from juli_backend.services.shopee_analytics.windows import Window
from tests.support.consent import grant_service_consent
from tests.support.shopee_analytics import CUR_START, PREV_START, seed_shopee_shop

CAPTURE_DAY = date(2026, 10, 20)
NOW = datetime(2026, 10, 21, 3, 0)  # naive UTC, after the capture day
#: order n=3 of the synthetic shop: delivered, CUR_START + 1, its own export fees
LATE_DAY = CUR_START + timedelta(days=1)
#: order n=12: delivered, CUR_START + 5, no fees of its own (the estimate, with the learned rate)
ESTIMATED_DAY = CUR_START + timedelta(days=5)


def _ref(n: int) -> str:
    return f"{n:032x}"


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def _seeded(session):
    seeded = await seed_shopee_shop(session, rules=True)  # stored rows built (the backfill)
    await grant_service_consent(session, seeded.shop_id)
    return seeded


async def _ingest_settlement(session, shop_id: uuid.UUID, rows: list[dict[str, Any]]) -> None:
    """Post the settlement, then run the shop chain's gold step on the ``shop.ingested`` events
    the real gateway emitted (ETL-R2: ingest rebuilds nothing inline)."""
    from juli_backend.services.ingest import events
    from juli_backend.workers import shop_chain

    body = {
        "source": "file",
        "source_version": "seller-centre-income-1",
        "captured_at": "2026-10-20T09:30:00+07:00",
        # the payload period is the CAPTURE day, not the orders' days (as on prod 29/11)
        "period": {
            "start": CAPTURE_DAY.isoformat(),
            "end": CAPTURE_DAY.isoformat(),
            "granularity": "period",
        },
        "rows": rows,
    }
    await svc.ingest(
        session,
        shop_id=shop_id,
        platform="shopee",
        dataset="order_income",
        body=svc.IngestBody.model_validate(body),
        token_id=None,
        now=NOW,
    )
    emitted = events.take_pending(session)
    assert [e.dataset for e in emitted] == ["order_income"]
    await shop_chain.apply_gold(session, shop_id, emitted)


async def _stored(session, shop_id: uuid.UUID, day: date) -> ShopeeShopMetricsDaily:
    return (
        await session.execute(
            select(ShopeeShopMetricsDaily)
            .where(ShopeeShopMetricsDaily.shop_id == shop_id, ShopeeShopMetricsDaily.day == day)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def _screen_profit(session, shop_id: uuid.UUID, day: date) -> Decimal | None:
    ctx = await loaders.load_context(session, shop_id)
    view = await service.load_view(session, shop_id, ctx, Window(day, day))
    profit = shop_profit_raw(view).profit
    return None if profit is None else Decimal(profit).quantize(Decimal("0.01"))


def _income(
    n: int, *, price: int, service_fee: int, paid_on: date, **more: int
) -> ShopeeOrderIncome:
    return ShopeeOrderIncome(
        id=uuid.uuid4(), platform="shopee", order_ref=_ref(n), paid_on=paid_on,
        product_price=Decimal(price), fee_service=Decimal(service_fee), fee_infra=Decimal(0),
        source="file", source_rank=2, source_version="t",
        **{k: Decimal(v) for k, v in more.items()},
    )  # fmt: skip


# -------------------------------------------------------------- path 1: the order's own day


async def test_a_late_settlement_rebuilds_its_orders_day_to_the_screens_profit(session):
    seeded = await _seeded(session)
    before = (await _stored(session, seeded.shop_id, LATE_DAY)).profit
    row = {
        "order_ref": _ref(3),  # no ordered_on: the day comes from the stored order lines
        "paid_on": "2026-10-19",
        "payout": 55000,
        "product_price": 100000,
        "fee_fixed": 25000,
        "fee_service": 9000,
        "fee_infra": 0,
        "fee_payment": 11000,
    }
    await _ingest_settlement(session, seeded.shop_id, [row])
    after = (await _stored(session, seeded.shop_id, LATE_DAY)).profit
    screen = await _screen_profit(session, seeded.shop_id, LATE_DAY)
    assert screen != before, "the settlement's fees change the day (else the test proves nothing)"
    assert after == screen


async def test_the_order_day_comes_from_the_settlement_when_no_line_names_it(session):
    seeded = await _seeded(session)
    got = await materialize.order_days(session, seeded.shop_id, [_ref(3), _ref(12), "f" * 32])
    assert got == [LATE_DAY, ESTIMATED_DAY]
    session.add(
        ShopeeOrderIncome(
            id=uuid.uuid4(), shop_id=seeded.shop_id, platform="shopee", order_ref="e" * 32,
            ordered_on=PREV_START, source="file", source_rank=2, source_version="t",
        )
    )  # fmt: skip
    await session.flush()
    assert await materialize.order_days(session, seeded.shop_id, ["e" * 32]) == [PREV_START]


# ------------------------------------------------------- path 2: the shop's learned fee rate


async def test_a_settlement_that_moves_the_fee_rate_rebuilds_every_estimated_day(session):
    seeded = await _seeded(session)
    for n in (101, 102, 103, 104, 105):  # 5 % phí dịch vụ: the shop is enrolled
        row = _income(n, price=100_000, service_fee=5_000, paid_on=PREV_START + timedelta(days=3))
        row.shop_id = seeded.shop_id
        session.add(row)
    await session.flush()
    await materialize.backfill_shop(session, seeded.shop_id)  # every day built with the 5 % rate
    stamped = (await _stored(session, seeded.shop_id, ESTIMATED_DAY)).detail
    assert stamped[materialize.FEE_RATE_KEY] == "0.0500"
    before = (await _stored(session, seeded.shop_id, ESTIMATED_DAY)).profit
    # a settlement for an order of ANOTHER day (n=106, PREV_START + 6) moves the rate to 12.5 %
    row = {
        "order_ref": _ref(106),
        "paid_on": "2026-10-19",
        "product_price": 100000,
        "fee_service": 50000,
        "fee_infra": 0,
    }
    await _ingest_settlement(session, seeded.shop_id, [row])
    after = await _stored(session, seeded.shop_id, ESTIMATED_DAY)
    screen = await _screen_profit(session, seeded.shop_id, ESTIMATED_DAY)
    assert screen != before, "the new rate changes the estimate (else the test proves nothing)"
    assert after.profit == screen
    assert after.detail[materialize.FEE_RATE_KEY] == "0.1250"


async def test_a_day_built_with_an_older_rate_is_outdated(session):
    seeded = await _seeded(session)
    assert await materialize.outdated_days(session, seeded.shop_id) == []
    row = await _stored(session, seeded.shop_id, ESTIMATED_DAY)
    row.detail = {**row.detail, materialize.FEE_RATE_KEY: "0.0300"}  # built with another rate
    await session.flush()
    assert await materialize.outdated_days(session, seeded.shop_id) == [ESTIMATED_DAY]
    assert await materialize.rebuild_outdated(session, seeded.shop_id) == 1
    assert await materialize.outdated_days(session, seeded.shop_id) == []


async def test_a_day_whose_orders_are_all_settled_carries_no_rate(session):
    seeded = await _seeded(session)
    for n in (1, 2):  # both orders of CUR_START settled
        row = _income(n, price=100_000, service_fee=5_000, paid_on=CUR_START)
        row.shop_id = seeded.shop_id
        session.add(row)
    await session.flush()
    await materialize.rebuild_days(session, seeded.shop_id, [CUR_START])
    assert (
        materialize.FEE_RATE_KEY not in (await _stored(session, seeded.shop_id, CUR_START)).detail
    )


# ------------------------------------------------------------------------------- the cap


async def test_order_days_past_the_cap_are_left_outdated_for_the_daily_rebuild(
    session, monkeypatch
):
    seeded = await _seeded(session)
    monkeypatch.setattr(materialize, "HOOK_MAX_DAYS", 2)
    built = []
    real = materialize.rebuild_days

    async def spy(s, shop_id, days):
        built.append(sorted(set(days)))
        return await real(s, shop_id, days)

    monkeypatch.setattr(materialize, "rebuild_days", spy)
    await materialize.after_ingest(
        session, seeded.shop_id, platform="shopee", dataset="order_lines",
        start=CUR_START + timedelta(days=6), end=CUR_START + timedelta(days=6),
        order_refs=[_ref(1), _ref(3), _ref(5)],
    )  # fmt: skip
    assert built == [[CUR_START + timedelta(days=2), CUR_START + timedelta(days=6)]]
    # the two older order days were not rebuilt inline: the daily rebuild_outdated takes them
    assert await materialize.outdated_days(session, seeded.shop_id) == [CUR_START, LATE_DAY]


# --------------------------------------------------------------------------- the nightly


class _Same:
    """A session factory over the test's one session (commit = flush)."""

    def __init__(self, session) -> None:
        self.session = session

    def __call__(self) -> _Same:
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc: object) -> None:
        return None


async def test_the_nightly_rebuild_heals_a_stale_shopee_day(session, monkeypatch):
    seeded = await _seeded(session)
    day = CUR_START + timedelta(days=6)
    row = await _stored(session, seeded.shop_id, day)
    good = row.profit
    row.profit = Decimal("1.00")  # stale: built before a write the hook missed
    await session.flush()
    monkeypatch.setattr(session, "commit", session.flush)
    report = await nightly.run_shopee_rebuild(
        _Same(session), today=day + timedelta(days=1), days=nightly.SHOPEE_NIGHTLY_DAYS
    )
    assert report.shops == 1 and report.failed == 0 and report.days >= 1
    assert (await _stored(session, seeded.shop_id, day)).profit == good


async def test_the_nightly_rebuild_reaches_only_recent_days(session, monkeypatch):
    seeded = await _seeded(session)
    seen: list[list[date]] = []

    async def spy(_s, _shop_id, days):
        seen.append(sorted(days))
        return len(days)

    monkeypatch.setattr(materialize, "rebuild_days", spy)
    monkeypatch.setattr(session, "commit", session.flush)
    today = CUR_START + timedelta(days=6)
    await nightly.run_shopee_rebuild(_Same(session), today=today, days=3)
    assert seen == [[today - timedelta(days=2), today - timedelta(days=1), today]]
    assert seeded.shop_id


async def test_one_shops_failure_never_stops_the_others(caplog):
    shops = [uuid.UUID(int=1), uuid.UUID(int=2)]
    done: list[uuid.UUID] = []

    async def enumerate_fn(_session):
        return list(shops)

    async def rebuild_fn(_session, shop_id, *, today, days):
        if shop_id == shops[0]:
            raise ValueError("synthetic")
        done.append(shop_id)
        return 3

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

    class _Scope:
        def __init__(self, *_a: object) -> None:
            pass

        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc: object) -> None:
            return None

    with caplog.at_level(logging.ERROR, logger=nightly.__name__):
        report = await nightly.run_shopee_rebuild(
            lambda: _Session(), today=date(2026, 11, 30), enumerate_fn=enumerate_fn,
            rebuild_fn=rebuild_fn, scope=_Scope,
        )  # fmt: skip
    assert done == [shops[1]] and report.failed == 1 and report.days == 3
    (line,) = [r for r in caplog.records if r.message.startswith("shopee_layer4_rebuild_shop")]
    assert "type=ValueError" in line.message and "step=rebuild" in line.message
    assert "synthetic" not in line.message  # type, step and frames only, never values


async def test_the_nightly_stops_starting_shops_when_its_budget_is_spent():
    shops = [uuid.UUID(int=i) for i in range(1, 5)]
    started: list[uuid.UUID] = []
    ticks = iter([0.0, 0.0, nightly.BUDGET_SECONDS + 1, nightly.BUDGET_SECONDS + 2] + [1e9] * 9)

    async def enumerate_fn(_session):
        return list(shops)

    async def rebuild_fn(_session, shop_id, *, today, days):
        started.append(shop_id)
        return 1

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def commit(self) -> None:
            return None

    report = await nightly.run_shopee_rebuild(
        lambda: _Session(), today=date(2026, 11, 30), enumerate_fn=enumerate_fn,
        rebuild_fn=rebuild_fn, clock=lambda: next(ticks), scope=None,
    )  # fmt: skip
    assert started == shops[:1] and report.skipped == 3


def test_the_nightly_rebuild_is_the_catchup_gold_step():
    """ETL-R2 (spec v7 §6.3): the 14-day backstop runs per shop as the gold step of the 02:00
    GMT+7 catch-up (``run_shopee_rebuild`` on that one shop), not its own beat."""
    from celery.schedules import crontab

    from juli_backend.workers import shop_chain
    from juli_backend.workers.celery_app import celery_app

    assert "shopee-layer4-rebuild" not in celery_app.conf.beat_schedule
    entry = celery_app.conf.beat_schedule["shop-chain-catchup"]
    assert entry["schedule"] == crontab(hour=19, minute=0)
    assert shop_chain.SHOPEE_WINDOW_DAYS == nightly.SHOPEE_NIGHTLY_DAYS
