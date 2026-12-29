"""EG-6: the chain's gold step makes ONE ``rebuild_days`` call per run, over the union of the
days every pending post touched; the order refs of a post never split the run. Synthetic shops."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from sqlalchemy import select

from juli_backend.jobs import shop_chain
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.services.ingest.events import SHOP_INPUTS, ShopIngested
from juli_backend.services.shopee_analytics import materialize
from tests.support.shopee_analytics import CUR_START, seed_shopee_shop

D0 = date(2026, 12, 1)


def _ev(start: date, end: date | None = None, *, refs=(), dataset="order_lines", changed=True):
    return ShopIngested(
        shop_id=uuid.uuid4(), platform="shopee", dataset=dataset, start=start,
        end=end or start, changed=changed, order_refs=tuple(refs),
    )  # fmt: skip


async def _spy(monkeypatch) -> list[list[date]]:
    calls: list[list[date]] = []

    async def fake_rebuild(_session, _shop_id, days):
        calls.append(sorted(days))
        return len(calls[-1])

    async def no_order_days(_session, _shop_id, _refs):
        return []

    async def no_stale(_session, _shop_id):
        return []

    monkeypatch.setattr(materialize, "rebuild_days", fake_rebuild)
    monkeypatch.setattr(materialize, "order_days", no_order_days)
    monkeypatch.setattr(materialize, "rate_stale_days", no_stale)
    return calls


async def test_many_posts_with_different_order_refs_make_one_rebuild_of_the_union(
    session, monkeypatch
):
    calls = await _spy(monkeypatch)
    evs = [
        _ev(D0, D0 + timedelta(days=2), refs=["a1", "a2"]),  # overlapping
        _ev(D0 + timedelta(days=1), D0 + timedelta(days=3), refs=["b1"]),
        _ev(D0 + timedelta(days=10), refs=["c1"]),  # disjoint
        _ev(D0 + timedelta(days=10), refs=["c2"]),  # same period, other refs
        _ev(D0 + timedelta(days=20), dataset="shop_overview"),
    ]
    rebuilt: set[date] = set()
    assert await shop_chain.apply_gold(session, uuid.uuid4(), evs, rebuilt) == 1
    expected = sorted({D0 + timedelta(days=n) for n in (0, 1, 2, 3, 10, 20)})
    assert calls == [expected]  # rebuilds per chain = 1, every touched day in it
    assert rebuilt == set(expected)


async def test_the_order_days_of_every_post_are_in_the_one_rebuild(session, monkeypatch):
    calls = await _spy(monkeypatch)
    late = {"a1": D0 - timedelta(days=5), "b1": D0 - timedelta(days=9)}

    async def order_days(_session, _shop_id, refs):
        return [late[r] for r in refs]

    monkeypatch.setattr(materialize, "order_days", order_days)
    evs = [_ev(D0, refs=["a1"]), _ev(D0 + timedelta(days=1), refs=["b1"])]
    await shop_chain.apply_gold(session, uuid.uuid4(), evs)
    assert calls == [sorted({D0, D0 + timedelta(days=1), *late.values()})]


async def test_unchanged_shop_input_and_ignored_posts_rebuild_nothing(session, monkeypatch):
    calls = await _spy(monkeypatch)
    evs = [
        _ev(D0, changed=False),
        _ev(D0, dataset=SHOP_INPUTS),
        _ev(D0, dataset="item_snapshot"),
    ]
    assert await shop_chain.apply_gold(session, uuid.uuid4(), evs) == 1  # the ignored one counts
    assert calls == []
    assert await shop_chain.apply_gold(session, uuid.uuid4(), evs[:2]) == 0
    assert calls == []


async def test_a_failed_rebuild_marks_every_touched_day_outdated_and_drops_no_post(
    session, monkeypatch
):
    marked: list[list[date]] = []

    async def boom(*_a, **_k):
        raise RuntimeError("synthetic")

    async def mark(_session, _shop_id, days):
        marked.append(sorted(days))

    calls = await _spy(monkeypatch)
    monkeypatch.setattr(materialize, "rebuild_days", boom)
    monkeypatch.setattr(materialize, "mark_failed", mark)
    evs = [_ev(D0, refs=["a"]), _ev(D0 + timedelta(days=5), refs=["b"])]
    rebuilt: set[date] = set()
    assert await shop_chain.apply_gold(session, uuid.uuid4(), evs, rebuilt) == 1
    assert marked == [[D0, D0 + timedelta(days=5)]] and rebuilt == set() and calls == []


async def _rows(session, shop_id):
    got = await session.execute(
        select(ShopeeShopMetricsDaily)
        .where(ShopeeShopMetricsDaily.shop_id == shop_id)
        .order_by(ShopeeShopMetricsDaily.day)
        .execution_options(populate_existing=True)
    )
    return [(r.day, r.gmv, r.orders, r.profit, r.detail) for r in got.scalars().all()]


async def test_coalesced_gold_rows_equal_the_per_event_rebuild_rows(session):
    """The proof the numbers do not move: rebuild a synthetic shop per event (the old way), keep
    the rows, spoil them, rebuild coalesced, and compare."""
    seeded = await seed_shopee_shop(session, rules=True)
    shop_id = seeded.shop_id
    first = CUR_START
    evs = [
        ShopIngested(shop_id=shop_id, platform="shopee", dataset="order_lines", start=first,
                     end=first + timedelta(days=2), order_refs=(f"{n:032x}",))
        for n in (1, 2, 3)
    ] + [
        ShopIngested(shop_id=shop_id, platform="shopee", dataset="order_lines",
                     start=first + timedelta(days=5), end=first + timedelta(days=6),
                     order_refs=(f"{n:032x}",))
        for n in (4, 5)
    ]  # fmt: skip
    for ev in evs:  # the old way: one after_ingest (one rebuild_days) per post
        await materialize.after_ingest(
            session, shop_id, platform=ev.platform, dataset=ev.dataset,
            start=ev.start, end=ev.end, order_refs=ev.order_refs,
        )  # fmt: skip
    old = await _rows(session, shop_id)
    assert old, "the synthetic shop has gold rows"
    touched: set[date] = set()
    for row in (
        await session.execute(
            select(ShopeeShopMetricsDaily).where(ShopeeShopMetricsDaily.shop_id == shop_id)
        )
    ).scalars():
        row.gmv = row.gmv + 1  # spoil: the coalesced run must restore every rebuilt day
    await session.flush()
    assert await _rows(session, shop_id) != old
    assert await shop_chain.apply_gold(session, shop_id, evs, touched) == 1
    assert touched, "the run rebuilt days"
    got = await _rows(session, shop_id)
    assert [r for r in got if r[0] in touched] == [r for r in old if r[0] in touched]
