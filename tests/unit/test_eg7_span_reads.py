"""EG-7 (batch-1228-egress, app-chain): a rebuild reads the period and promotion rows that overlap
its days once per run of days, not once per day; the stored rows are the same."""

from __future__ import annotations

import contextlib
import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select

from juli_backend.models.platform_data import PlatformPeriodMetric, PlatformPromotion
from juli_backend.models.shopee_metrics import (
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
    ShopeeSourceMetricsDaily,
)
from juli_backend.repositories.shopee_analytics import (
    PlatformPeriodMetricsRepo,
    PlatformPromotionsRepo,
    period_span_reads,
    span_segments,
)
from juli_backend.services.shopee_analytics import materialize
from tests.support.shopee_analytics import (
    CUR_END,
    CUR_START,
    PREV_START,
    _src,
    seed_shopee_shop,
)

#: when a row was written, not what it holds: a rebuild stamps built_at every time
_SKIP = {"id", "created_at", "updated_at", "built_at"}


def test_span_segments_cut_where_the_gap_is_wider_than_a_week():
    d = date(2026, 10, 1)
    days = [d, d + timedelta(days=1), d + timedelta(days=8), d + timedelta(days=20)]
    assert span_segments(days) == [
        (d, d + timedelta(days=8)),
        (d + timedelta(days=20), d + timedelta(days=20)),
    ]
    assert span_segments([]) == []


async def _stored(session, shop_id) -> dict[str, list[tuple]]:
    out: dict[str, list[tuple]] = {}
    for model in (ShopeeShopMetricsDaily, ShopeeProductMetricsDaily, ShopeeSourceMetricsDaily):
        cols = [c.key for c in model.__table__.columns if c.key not in _SKIP]
        _COLUMNS[model.__tablename__] = cols
        got = await session.execute(
            select(model).where(model.shop_id == shop_id).execution_options(populate_existing=True)
        )
        out[model.__tablename__] = sorted(
            (tuple(str(getattr(r, c)) for c in cols) for r in got.scalars().all()),
        )
    return out


def _differing(old: dict[str, list[tuple]], new: dict[str, list[tuple]]) -> list[str]:
    """``table.column`` names whose stored values differ (the failure message)."""
    out = []
    for name in old:
        cols = _COLUMNS[name]
        for a, b in zip(old[name], new[name], strict=False):
            out += [f"{name}.{c}" for c, x, y in zip(cols, a, b, strict=True) if x != y]
        if len(old[name]) != len(new[name]):
            out.append(f"{name}: {len(old[name])} rows vs {len(new[name])}")
    return sorted(set(out))


_COLUMNS: dict[str, list[str]] = {}


async def _spoil(session, shop_id) -> None:
    for row in (
        await session.execute(
            select(ShopeeShopMetricsDaily).where(ShopeeShopMetricsDaily.shop_id == shop_id)
        )
    ).scalars():
        row.gmv = (row.gmv or 0) + 1
    await session.flush()


def _count_reads(monkeypatch) -> Counter:
    calls: Counter = Counter()
    for repo in (PlatformPeriodMetricsRepo, PlatformPromotionsRepo):
        real = repo._overlapping

        async def spy(self, shop_id, *, _real=real, _repo=repo.__name__, **kw):
            calls[(_repo, kw["start"], kw["end"], repr(sorted(kw.items())))] += 1
            return await _real(self, shop_id, **kw)

        monkeypatch.setattr(repo, "_overlapping", spy)
    return calls


async def test_rebuilt_rows_are_the_same_with_and_without_the_span_reads(session, monkeypatch):
    """The proof the numbers do not move (EG-6 pattern): rebuild per-day reads, keep the rows,
    spoil them, rebuild with the span reads, compare every stored column."""
    seeded = await seed_shopee_shop(session, rules=True)
    shop_id = seeded.shop_id
    days = [PREV_START + timedelta(days=i) for i in range((CUR_END - PREV_START).days + 1)]
    days.append(CUR_END + timedelta(days=12))  # a second span after a gap

    with monkeypatch.context() as m:
        m.setattr(materialize, "period_span_reads", lambda *_a: contextlib.nullcontext())
        assert await materialize.rebuild_days(session, shop_id, days) == len(days)
    old = await _stored(session, shop_id)
    assert old["shop_metrics_daily"], "the seeded shop has gold rows"

    await _spoil(session, shop_id)
    assert await _stored(session, shop_id) != old
    calls = _count_reads(monkeypatch)
    assert await materialize.rebuild_days(session, shop_id, days) == len(days)
    new = await _stored(session, shop_id)
    assert new == old, _differing(old, new)
    assert calls, "the rebuild read period / promotion rows through the span"


async def test_each_read_of_a_rebuild_hits_the_database_once_per_span(session, monkeypatch):
    seeded = await seed_shopee_shop(session, rules=True)
    shop_id = seeded.shop_id
    days = [CUR_START + timedelta(days=i) for i in range((CUR_END - CUR_START).days + 1)]

    per_day = _count_reads(monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(materialize, "period_span_reads", lambda *_a: contextlib.nullcontext())
        await materialize.rebuild_days(session, shop_id, days)
    before = sum(per_day.values())

    monkeypatch.undo()
    spanned = _count_reads(monkeypatch)
    await materialize.rebuild_days(session, shop_id, days)
    assert spanned and all(n == 1 for n in spanned.values()), spanned
    # the per-day reads of the days' own window are one read of the run (CUR_START..CUR_END)
    assert (CUR_START, CUR_END) in {(k[1], k[2]) for k in spanned}
    assert sum(spanned.values()) < before


async def test_a_wider_window_or_another_shop_reads_the_same_rows(session, monkeypatch):
    seeded = await seed_shopee_shop(session, rules=True)
    shop_id = seeded.shop_id
    repo = PlatformPeriodMetricsRepo(session)
    reach = timedelta(days=45)

    async def ids(start, end, shop=shop_id):
        rows = await repo.overlapping(shop, datasets=["product_period"], start=start, end=end)
        return sorted(r.id for r in rows)

    days = [CUR_START + timedelta(days=i) for i in range(7)]
    plain = {d: await ids(d - reach, d + reach) for d in days}
    calls = _count_reads(monkeypatch)
    with period_span_reads(shop_id, days):
        spanned = {d: await ids(d - reach, d + reach) for d in days}
        other = await ids(CUR_START, CUR_END, shop=uuid.uuid4())
    assert spanned == plain and any(plain.values())
    # one read for the seven day-anchored windows (widened by the run), one for the other shop
    assert sum(calls.values()) == 2
    assert (CUR_START, CUR_END) in {(k[1], k[2]) for k in calls}
    assert other == []


async def test_inside_a_span_each_day_sees_only_the_rows_that_overlap_it(session):
    """One read serves the whole run of days; what each day's window gets back is cut to the rows
    overlapping THAT window (``_overlap``). Rows sit on different days of a 3-day span: a day
    never sees its neighbours' rows, for the period and the promotion reads alike."""
    seeded = await seed_shopee_shop(session)
    shop_id = seeded.shop_id
    d = date(2026, 9, 10)
    days = [d + timedelta(days=i) for i in range(3)]
    windows = [(day, day) for day in days] + [(d, d + timedelta(days=1))]
    stamped = datetime(2026, 9, 20, 3, 0)
    for start, end in [*windows, (d + timedelta(days=3), d + timedelta(days=3))]:
        session.add(
            PlatformPeriodMetric(
                shop_id=shop_id,
                dataset="product_period",
                period_start=start,
                period_end=end,
                item_id="eg7-window",
                variation_id="",
                stream="total",
                order_type="confirmed",
                orders=Decimal(1),
                gmv=Decimal(1),
                confidence="high",
                extra={},
                mapper_version=1,
                **_src(captured_at=stamped, updated_at=stamped),
            )  # fmt: skip
        )
        session.add(
            PlatformPromotion(
                shop_id=shop_id,
                promo_type="bundle",
                program_name=f"eg7 {start} {end}",
                starts_at=datetime.combine(start, datetime.min.time()),
                ends_at=datetime.combine(end, datetime.min.time()),
                ordinal=0,
                period_start=start,
                period_end=end,
                order_type="none",
                status="2",
                extra={},
                **_src(captured_at=stamped, updated_at=stamped),
            )  # fmt: skip
        )
    await session.flush()
    periods, promotions = PlatformPeriodMetricsRepo(session), PlatformPromotionsRepo(session)

    async def seen(day: date) -> tuple[set, set]:
        got = await periods.overlapping(
            shop_id, datasets=["product_period"], start=day, end=day, item_id="eg7-window"
        )
        promos = await promotions.overlapping(
            shop_id, promo_types=["bundle"], start=day, end=day, order_types=["none"]
        )
        return (
            {(r.period_start, r.period_end) for r in got},
            {(r.period_start, r.period_end) for r in promos if r.program_name.startswith("eg7 ")},
        )

    with period_span_reads(shop_id, days):
        spanned = {day: await seen(day) for day in days}
    for day in days:
        own = {(s, e) for s, e in windows if s <= day <= e}
        assert spanned[day] == (own, own), day
    assert spanned == {day: await seen(day) for day in days}  # the same as without the span
