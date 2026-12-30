"""ETL-B4: the stored bottleneck engine result (``bottleneck_signals``) and the chain step.

- a stored row IS ``run_engine``'s output on ``load_engine_input`` (no recomputation), ranked in
  the engine's order; skipped keys are stored with their reason and NULL figures;
- the writer replaces (DELETE + INSERT): a second run of one key gives the same rows, once;
- ``stale`` is three-valued: Shopee true / false from ``data_check``, TikTok NULL;
- the chain's ``bottleneck`` step runs between ``data_check`` and ``signals`` on both platforms
  and never raises (G-NOBLOCK): a failure is logged and recorded in the context;
- the deploy backfill writes the two end days before the newest per window (never the newest:
  the chain step writes it, knowing ``stale``; verify F3), re-checks the stamp under the key's
  lock, and a second run writes nothing (stamp ``ENGINE_VERSION``); another version's rows of
  those days are rewritten;
- the deploy backfill is queued when a worker starts;
- (rulings 2026-12-28) money figures are ``numeric`` (VND to the cent), the metric's own figures
  exact ``numeric``, ratios double precision, and each round-trips from the engine's float;
  duplicate keys are logged per run; every judged (shop, window, end day) holds ONE marker row
  (``status`` ``judged``), so "clear" (marker only) differs from "did not run" (nothing).
Synthetic shops and figures only (the ``session`` fixture is SQLite, not Postgres; the Postgres
half is ``tests/integration/test_b4_bottleneck_signals_db.py``).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from typing import Any

import pytest
from sqlalchemy import select, update

from juli_backend.jobs import bottleneck_signals as bs
from juli_backend.jobs import metric_windows as mw
from juli_backend.jobs import shop_chain
from juli_backend.models.bottleneck_signals import BottleneckSignal
from juli_backend.models.shopee_metrics import ShopeeProductMetricsDaily
from juli_backend.repositories.bottleneck_signals import BottleneckSignalsRepo
from juli_backend.services.bottleneck_engine import (
    ENGINE_VERSION,
    CardKey,
    EngineResult,
    Signal,
    Skipped,
    run_engine,
)
from tests.unit.test_b18_metric_windows import START, _Factory, _seed, _shop

DAYS = 150
NEWEST = START + timedelta(days=DAYS - 1)
NOW = datetime(2026, 12, 28, 3, tzinfo=UTC)


async def _seeded(session, platform="shopee"):
    """150 gold days, then a collapse of item 1001's views in the last week (a funnel signal),
    with the windows and baselines the windows step would store."""
    shop = await _shop(session, platform)
    await _seed(session, shop.id, days=DAYS)
    await session.execute(
        update(ShopeeProductMetricsDaily)
        .where(
            ShopeeProductMetricsDaily.shop_id == shop.id,
            ShopeeProductMetricsDaily.item_id == "1001",
            ShopeeProductMetricsDaily.day > NEWEST - timedelta(days=7),
        )
        .values(views=5, clicks=1, gmv=D(100_000), orders=1)
    )
    await mw.rebuild_shop(session, shop.id, platform)
    await session.flush()
    return shop


#: the metric's own figures (a count, a ratio or VND, by metric): exact numeric
EXACT = ("current", "reference", "bound", "sigma")
#: VND: numeric(18, 2), as money is elsewhere (``metric_windows``)
MONEY = ("delta_gmv", "delta_profit")
#: shares and percentages: double precision
RATIO = ("drop_pct", "share_of_period_gmv", "explained_share")
CENT = D("0.01")


async def _stored(session, shop_id, n=7, end=NEWEST) -> list[BottleneckSignal]:
    return await BottleneckSignalsRepo(session).rows(shop_id, n, end)


def _judged(rows) -> list:
    return [r for r in rows if (r["status"] if isinstance(r, dict) else r.status) == "judged"]


def _engine_rows(rows) -> list:
    return [r for r in rows if (r["status"] if isinstance(r, dict) else r.status) != "judged"]


def _same(stored: Any, engine: float | None, field: str) -> bool:
    """A stored figure equals the engine's float: exact on the row the writer builds; the SQLite
    session returns 10 decimals of a numeric (SQLAlchemy's default scale; Postgres returns the
    stored value), so a read-back compares to 1e-10."""
    if engine is None or stored is None:
        return stored is engine
    if field in MONEY:
        return abs(D(str(stored)) - D(repr(engine)).quantize(CENT)) <= CENT / 2
    return float(stored) == pytest.approx(engine, rel=1e-9, abs=1e-10)


def _content(row: BottleneckSignal) -> tuple:
    skip = {"id", "computed_at", "shop_id"}
    return tuple(
        getattr(row, c.name) for c in BottleneckSignal.__table__.columns if c.name not in skip
    )


async def _engine(session, shop_id, platform="shopee", n=7, end=NEWEST):
    return run_engine(await mw.load_engine_input(session, shop_id, platform, n, end))


async def _step(session, shop_id, platform, *, stale=None, skip_stale=False):
    ctx = shop_chain.new_context(shop_id, platform)
    if not skip_stale:
        ctx["stale"] = stale
    return await shop_chain.run_step("bottleneck", _Factory(session), ctx, now=NOW)


# -- a row is the engine's output -------------------------------------------------------------


async def test_the_fixture_has_signals_and_skipped_keys(session):
    shop = await _seeded(session)
    result = await _engine(session, shop.id)
    assert result.signals and result.skipped  # the fixture is not vacuous


async def test_a_stored_row_is_run_engine_output_in_the_engine_order(session):
    shop = await _seeded(session)
    result = await _engine(session, shop.id)
    await bs.write_end_day(session, shop.id, "shopee", 7, NEWEST, stale=False)

    rows = await _stored(session, shop.id)
    signals = [r for r in rows if r.status == "signal"]
    assert [r.rank for r in signals] == list(range(1, len(result.signals) + 1))
    for row, s in zip(signals, result.signals, strict=True):
        assert (row.level, row.item_id or None, row.metric) == (
            s.key.level, s.key.item_id, s.key.metric,
        )  # fmt: skip
        for f in (
            "kind", "path", "current", "reference", "bound", "sigma", "drop_pct", "delta_gmv",
            "delta_profit", "share_of_period_gmv", "explained_share",
        ):  # fmt: skip
            if f in ("kind", "path"):
                assert getattr(row, f) == getattr(s, f), f
            else:
                assert _same(getattr(row, f), getattr(s, f), f), f
        assert row.notes == list(s.notes)
        assert [x["name"] for x in row.strategies] == [x.name for x in s.strategies]
        assert [(h["name"], h["reason"]) for h in row.hidden_strategies] == [
            (h.strategy.name, h.reason) for h in s.hidden_strategies
        ]
        assert row.skip_reason is None
    assert all(r.engine_version == ENGINE_VERSION and r.platform == "shopee" for r in rows)
    expected, _dupes = bs.signal_rows(result, platform="shopee", stale=False)
    assert len(rows) == len(expected) and len(_judged(rows)) == 1


def test_each_figure_round_trips_from_the_engine_float_in_its_column_type():
    awkward = (1 / 3, 0.1 + 0.2, 123_456.789, 1e-12, 2.5e9 / 7)
    key = CardKey("product", "1001", "aov")
    sig = Signal(key, "a", "funnel", *awkward[:2], awkward[2], awkward[3], 0.123456789, 1e6 / 3,
                 -2e5 / 3, 1 / 7, 2 / 7)  # fmt: skip
    rows, _ = bs.signal_rows(EngineResult((sig,), ()), platform="shopee", stale=None)
    (row,) = _engine_rows(rows)
    for f in EXACT:  # numeric without scale: the float's shortest repr, exact both ways
        assert isinstance(row[f], D) and float(row[f]) == getattr(sig, f), f
    for f in MONEY:  # VND to the cent
        assert row[f] == D(repr(getattr(sig, f))).quantize(CENT), f
    for f in RATIO:
        assert row[f] == getattr(sig, f) and isinstance(row[f], float), f
    cols = BottleneckSignal.__table__.c
    assert [(cols[f].type.precision, cols[f].type.scale) for f in MONEY] == [(18, 2)] * 2
    assert all(cols[f].type.precision is None for f in EXACT)
    assert all(type(cols[f].type).__name__ == "Float" for f in RATIO)


async def test_skipped_keys_are_stored_with_their_reason_and_no_figure(session):
    shop = await _seeded(session)
    result = await _engine(session, shop.id)
    await bs.write_end_day(session, shop.id, "shopee", 7, NEWEST, stale=False)

    skipped = [r for r in await _stored(session, shop.id) if r.status == "skipped"]
    assert skipped
    first = {}
    for sk in result.skipped:
        first.setdefault((sk.key.level, sk.key.item_id or "", sk.key.metric), sk.reason)
    signal_keys = {(s.key.level, s.key.item_id or "", s.key.metric) for s in result.signals}
    want = {k: v for k, v in first.items() if k not in signal_keys}
    assert {(r.level, r.item_id, r.metric): r.skip_reason for r in skipped} == want
    for r in skipped:
        assert r.rank is None and r.current is None and r.delta_gmv is None
        assert r.strategies is None and r.kind is None


def test_one_key_named_twice_is_stored_once_signal_first():
    from juli_backend.services.bottleneck_engine import CardKey, EngineResult, Signal, Skipped

    key = CardKey("product", "1001", "ctr")
    sig = Signal(key, "b", "funnel", 0.01, 0.02, None, None, 0.5, 10.0, None, 0.1)
    result = EngineResult((sig,), (Skipped(key, "not_evaluable"), Skipped(key, "no_reference")))
    rows, dupes = bs.signal_rows(result, platform="tiktok", stale=None)
    assert dupes == 2
    assert [(r["status"], r["rank"], r["stale"]) for r in rows] == [
        ("signal", 1, None),
        ("judged", None, None),
    ]


async def test_the_duplicate_count_is_logged_per_run_without_client_data(
    session, monkeypatch, caplog
):
    shop = await _seeded(session)
    key = CardKey("product", "1001", "ctr")
    sig = Signal(key, "b", "funnel", 0.01, 0.02, None, None, 0.5, 10.0, None, 0.1)

    def twice(_inp):
        return EngineResult((sig,), (Skipped(key, "not_evaluable"), Skipped(key, "no_reference")))

    monkeypatch.setattr(bs, "run_engine", twice)
    with caplog.at_level(logging.INFO):
        wrote = await bs.write_end_day(session, shop.id, "shopee", 7, NEWEST, stale=None)
    assert wrote.duplicates == 2
    (line,) = [r for r in caplog.records if r.getMessage() == "bottleneck_signals_duplicate_keys"]
    assert (line.shop_id, line.window_days, line.end_day, line.duplicates) == (
        str(shop.id), 7, NEWEST.isoformat(), 2,
    )  # fmt: skip
    assert "1001" not in str(line.__dict__)  # no item id, no figure

    monkeypatch.setattr(bs, "run_engine", lambda _inp: EngineResult((sig,), ()))
    caplog.clear()
    await bs.write_end_day(session, shop.id, "shopee", 7, NEWEST, stale=None)
    assert not [r for r in caplog.records if "duplicate" in r.getMessage()]


# -- the judged marker ----------------------------------------------------------------------------


async def test_a_clear_day_holds_the_marker_only(session, monkeypatch):
    shop = await _seeded(session)
    monkeypatch.setattr(bs, "run_engine", lambda _inp: EngineResult((), ()))
    wrote = await bs.write_end_day(session, shop.id, "shopee", 7, NEWEST, stale=False)
    rows = await _stored(session, shop.id)
    assert (wrote.signals, wrote.skipped) == (0, 0)
    assert [(r.status, r.level, r.item_id, r.metric, r.rank, r.skip_reason) for r in rows] == [
        ("judged", "shop", "", bs.JUDGED_METRIC, None, None)
    ]
    assert (rows[0].engine_version, rows[0].stale, rows[0].platform) == (
        ENGINE_VERSION, False, "shopee",
    )  # fmt: skip


async def test_a_day_the_step_did_not_run_holds_nothing(session):
    shop = await _seeded(session)
    await _step(session, shop.id, "shopee", stale=False)
    assert len(_judged(await _stored(session, shop.id))) == 1
    assert await _stored(session, shop.id, 7, NEWEST - timedelta(days=1)) == []  # not run


async def test_a_rerun_keeps_one_marker_and_the_same_state(session):
    shop = await _seeded(session)
    for _ in range(2):
        await _step(session, shop.id, "shopee", stale=False)
    markers = (
        await session.execute(
            select(BottleneckSignal.window_days, BottleneckSignal.end_day).where(
                BottleneckSignal.shop_id == shop.id, BottleneckSignal.status == "judged"
            )
        )
    ).all()
    assert sorted(markers) == [(n, NEWEST) for n in (7, 30, 90)]


async def test_delete_and_insert_twice_gives_the_same_rows_once(session):
    shop = await _seeded(session)
    first = await bs.write_end_day(session, shop.id, "shopee", 7, NEWEST, stale=False)
    before = [_content(r) for r in await _stored(session, shop.id)]
    second = await bs.write_end_day(session, shop.id, "shopee", 7, NEWEST, stale=False)
    after = [_content(r) for r in await _stored(session, shop.id)]
    assert first == second and before == after
    assert len(after) == first.signals + first.skipped + 1  # + the judged marker
    count = (
        await session.execute(
            select(BottleneckSignal.id).where(BottleneckSignal.shop_id == shop.id)
        )
    ).all()
    assert len(count) == len(after)


# -- the chain step -----------------------------------------------------------------------------


@pytest.mark.parametrize("stale", [True, False])
async def test_shopee_rows_carry_the_data_check_answer(session, stale):
    shop = await _seeded(session)
    ctx = await _step(session, shop.id, "shopee", stale=stale)
    assert set(ctx["bottleneck"]) == {"7", "30", "90", "seconds"}
    for n in (7, 30, 90):
        end = ctx["bottleneck"][str(n)]["end_day"]
        rows = await _stored(session, shop.id, n, datetime.fromisoformat(end).date())
        assert rows and {r.stale for r in rows} == {stale}


async def test_tiktok_rows_are_unchecked_null_after_the_real_data_check(session):
    shop = await _seeded(session, "tiktok")
    ctx = shop_chain.new_context(shop.id, "tiktok")
    for name in ("data_check", "bottleneck"):
        ctx = await shop_chain.run_step(name, _Factory(session), ctx, now=NOW)
    assert "stale" not in ctx  # data_check is Shopee-only today
    rows = await _stored(session, shop.id)
    assert rows and {r.stale for r in rows} == {None}
    assert {r.platform for r in rows} == {"tiktok"}


async def test_the_step_writes_the_newest_end_day_of_each_window(session):
    shop = await _seeded(session)
    ctx = await _step(session, shop.id, "shopee", stale=False)
    assert {ctx["bottleneck"][str(n)]["end_day"] for n in (7, 30, 90)} == {NEWEST.isoformat()}
    print("bottleneck step seconds on the 150-day fixture:", ctx["bottleneck"]["seconds"])


async def test_a_shop_with_no_windows_writes_nothing(session):
    shop = await _shop(session)
    ctx = await _step(session, shop.id, "shopee", stale=False)
    assert ctx["bottleneck"]["7"] is None
    assert (await session.execute(select(BottleneckSignal.id))).all() == []


async def test_the_step_never_raises_and_the_chain_goes_on(session, monkeypatch, caplog):
    shop = await _seeded(session)

    def boom(_inp):
        raise RuntimeError("synthetic failure 123")

    monkeypatch.setattr(bs, "run_engine", boom)
    with caplog.at_level(logging.ERROR):
        ctx = await _step(session, shop.id, "shopee", stale=False)
    assert ctx["bottleneck"]["7"] == {"failed": "RuntimeError"}  # no marker: did not run
    assert ctx["steps"]["bottleneck"]  # the step finished: the next step runs
    logged = [
        r for r in caplog.records if r.getMessage().startswith("shop_chain_bottleneck_failed")
    ]
    assert len(logged) == 3 and all("synthetic failure 123" not in r.getMessage() for r in logged)
    assert await _stored(session, shop.id) == []


async def test_a_non_finite_figure_fails_the_window_and_writes_no_marker(session, monkeypatch):
    """Verify F9 (a): a NaN figure raises in the row builder, before any DELETE or INSERT; the
    step records the failure, the chain goes on, and no row (no marker) is written."""
    shop = await _seeded(session)
    bad = Signal(CardKey("shop", None, "aov"), "a", "funnel", float("nan"), 1.0, None, None, 0.1,
                 1.0, None, 0.1)  # fmt: skip
    monkeypatch.setattr(bs, "run_engine", lambda _inp: EngineResult((bad,), ()))
    ctx = await _step(session, shop.id, "shopee", stale=False)
    assert ctx["bottleneck"]["7"] == {"failed": "ValueError"}
    assert ctx["steps"]["bottleneck"]
    assert await _stored(session, shop.id) == []


async def test_a_failed_write_fails_the_window_and_writes_no_marker(session, monkeypatch):
    """Verify F9 (b): the writer itself raising (the DB write) is a failed window: recorded, the
    chain goes on, no row (no marker)."""
    shop = await _seeded(session)

    async def refuses(self, *_a, **_k):
        raise RuntimeError("synthetic write failure")

    monkeypatch.setattr(BottleneckSignalsRepo, "replace", refuses)
    ctx = await _step(session, shop.id, "shopee", stale=False)
    assert ctx["bottleneck"]["7"] == {"failed": "RuntimeError"}
    assert ctx["steps"]["bottleneck"]
    assert await _stored(session, shop.id) == []


def test_the_step_sits_between_data_check_and_the_reco_signals_step():
    steps = shop_chain.STEPS
    assert steps.index("bottleneck") == steps.index("data_check") + 1
    # ETL-B5: card sync reads what this step wrote, right after it
    assert steps.index("card_sync") == steps.index("bottleneck") + 1
    assert steps.index("signals") == steps.index("card_sync") + 1
    assert shop_chain.STEP_FNS["bottleneck"].__name__ == "_bottleneck"


def test_the_engine_version_fits_the_column():
    assert 0 < len(ENGINE_VERSION) <= BottleneckSignal.__table__.c.engine_version.type.length


# -- the deploy backfill --------------------------------------------------------------------------


async def _backfill(session, shop, platform="shopee"):
    report = bs.BackfillReport()
    await bs.backfill_shop(session, shop.id, platform, report)
    await session.flush()
    return report


async def _all(session, shop_id) -> list[tuple]:
    rows = (
        (await session.execute(select(BottleneckSignal).where(BottleneckSignal.shop_id == shop_id)))
        .scalars()
        .all()
    )
    return sorted((r.id, r.window_days, r.end_day, r.metric, r.computed_at) for r in rows)


async def test_the_backfill_writes_the_two_days_before_the_newest_then_nothing(session):
    shop = await _seeded(session)
    first = await _backfill(session, shop)
    assert first.by_window == {7: 2, 30: 2, 90: 2} and first.rows > 0
    days = {
        (n, d)
        for n, d in (
            await session.execute(
                select(BottleneckSignal.window_days, BottleneckSignal.end_day).where(
                    BottleneckSignal.shop_id == shop.id
                )
            )
        ).all()
    }
    assert {d for _, d in days} == {NEWEST - timedelta(days=i) for i in (1, 2)}
    stored = await _all(session, shop.id)

    markers = (
        await session.execute(
            select(BottleneckSignal.window_days, BottleneckSignal.end_day).where(
                BottleneckSignal.shop_id == shop.id, BottleneckSignal.status == "judged"
            )
        )
    ).all()
    assert sorted(markers) == sorted(days)  # one marker per backfilled (window, end day)
    assert len(markers) == 6

    second = await _backfill(session, shop)
    assert (second.end_days_written, second.rows) == (0, 0)
    assert await bs.pending_end_days(session, shop.id) == []
    assert await _all(session, shop.id) == stored  # same ids: nothing deleted or inserted


async def test_the_backfill_skips_what_the_chain_step_wrote(session):
    shop = await _seeded(session)
    await _step(session, shop.id, "shopee", stale=True)
    report = await _backfill(session, shop)
    assert report.by_window == {7: 2, 30: 2, 90: 2}
    newest = await _stored(session, shop.id)
    assert {r.stale for r in newest} == {True}  # the chain's row is kept
    older = await _stored(session, shop.id, 7, NEWEST - timedelta(days=1))
    assert older and {r.stale for r in older} == {None}  # no data check judged it


async def test_another_engine_versions_rows_are_rewritten(session):
    shop = await _seeded(session)
    await _backfill(session, shop)
    await session.execute(
        update(BottleneckSignal)
        .where(BottleneckSignal.shop_id == shop.id, BottleneckSignal.window_days == 30)
        .values(engine_version="b4.0")
    )
    report = await _backfill(session, shop)
    assert report.by_window == {30: 2}
    versions = (
        await session.execute(
            select(BottleneckSignal.engine_version).where(BottleneckSignal.shop_id == shop.id)
        )
    ).scalars()
    assert set(versions) == {ENGINE_VERSION}


async def test_run_backfill_covers_every_listed_shop_and_one_failure_stops_none(
    session, monkeypatch
):
    good, bad = await _seeded(session), await _seeded(session, "tiktok")

    async def listed(_session):
        return [(bad.id, "tiktok"), (good.id, "shopee")]

    real = bs.write_end_day

    async def fails_for_bad(session_, shop_id, *a, **k):
        if shop_id == bad.id:
            raise RuntimeError("synthetic")
        return await real(session_, shop_id, *a, **k)

    monkeypatch.setattr(bs, "chain_shops", listed)
    monkeypatch.setattr(bs, "write_end_day", fails_for_bad)
    report = await bs.run_backfill(_Factory(session))
    assert (report.shops, report.failed, report.end_days_written) == (2, 1, 6)


async def test_a_chain_write_keeps_its_stale_answer_through_a_backfill(session):
    """Verify F3 (b): the chain wrote the newest end day with stale=true; the backfill leaves it,
    also after a version bump (the next chain run rewrites it, knowing stale)."""
    shop = await _seeded(session)
    await _step(session, shop.id, "shopee", stale=True)
    await _backfill(session, shop)
    assert {r.stale for r in await _stored(session, shop.id)} == {True}

    await session.execute(
        update(BottleneckSignal)
        .where(BottleneckSignal.shop_id == shop.id)
        .values(engine_version="b4.0")
    )
    report = await _backfill(session, shop)
    assert report.by_window == {7: 2, 30: 2, 90: 2}  # the older days, rewritten
    newest = await _stored(session, shop.id)
    assert {(r.stale, r.engine_version) for r in newest} == {(True, "b4.0")}


async def test_the_backfill_rechecks_the_stamp_under_the_lock(session, monkeypatch):
    """Verify F3 (a): the chain writes a day between the backfill's pending check and its write;
    the re-check under the key's lock (same transaction) sees the stamp and writes nothing."""
    shop = await _seeded(session)
    day = NEWEST - timedelta(days=1)

    async def checked_before_the_chain_wrote(_session, _shop_id):
        await bs.write_end_day(session, shop.id, "shopee", 7, day, stale=True)  # the chain
        return [(7, day)]

    monkeypatch.setattr(bs, "pending_end_days", checked_before_the_chain_wrote)
    report = await _backfill(session, shop)
    assert (report.end_days_written, report.rows) == (0, 0)
    rows = await _stored(session, shop.id, 7, day)
    assert rows and {r.stale for r in rows} == {True}


def test_the_backfill_is_queued_when_a_worker_starts():
    from celery.signals import worker_ready

    from juli_backend.workers.tasks import bottleneck_signals_backfill as task

    receivers = [r[1]() if callable(r[1]) else r[1] for r in worker_ready.receivers]
    assert task._backfill_at_worker_start in receivers
    assert task.BOTTLENECK_SIGNALS_BACKFILL_TASK == "juli_backend.bottleneck_signals_backfill"
