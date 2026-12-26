"""ETL-B3: windows carry a windows version; the chain's windows step rebuilds a shop whose rows an
older version wrote, automatically (the gold ``rebuild_outdated`` pattern: no manual step).

(a) a shop with old-version rows gets a full rebuild in the step, every row at the current version;
(b) a second run takes the changed-days path (no full rebuild);
(c) a shop with no windows behaves as before (no day, nothing written);
(d) a failing rebuild is logged (type only) and never stops the chain.
Synthetic shops and figures only.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from juli_backend.jobs import metric_windows as mw
from juli_backend.jobs import shop_chain
from juli_backend.models.metric_windows import MetricWindow
from tests.unit.test_b18_metric_windows import (
    START,
    _baselines,
    _Factory,
    _seed,
    _shop,
    _windows,
)


async def _stamps(session, shop_id) -> set[str | None]:
    stmt = select(MetricWindow.derivation_version).where(MetricWindow.shop_id == shop_id)
    return set((await session.execute(stmt)).scalars().all())


async def _age(session, shop_id) -> None:
    """What the rows look like after a deploy that bumped the windows version."""
    await session.execute(
        update(MetricWindow)
        .where(MetricWindow.shop_id == shop_id)
        .values(derivation_version="2026-12-23.1")
    )


def test_the_stamp_fits_the_column_and_names_both_versions():
    assert len(mw.WINDOWS_STAMP) <= MetricWindow.__table__.c.derivation_version.type.length
    assert mw.WINDOWS_VERSION in mw.WINDOWS_STAMP
    from juli_backend.services.metrics.registry import DERIVATION_VERSION

    assert DERIVATION_VERSION in mw.WINDOWS_STAMP


async def _step(session, shop_id, platform, days=()):
    ctx = shop_chain.new_context(shop_id, platform)
    ctx["gold_days"] = [d.isoformat() for d in days]
    return await shop_chain.run_step("windows", _Factory(session), ctx, now=datetime.now(UTC))


@pytest.mark.parametrize("platform", ["shopee", "tiktok"])
async def test_old_version_rows_get_a_full_rebuild_then_the_normal_path(session, platform):
    shop = await _shop(session, platform)
    await _seed(session, shop.id, days=40)
    await mw.rebuild_shop(session, shop.id, platform)
    full = len(await _windows(session, shop.id))
    await _age(session, shop.id)
    # (a) a changed day of the newest week only, yet every window is rewritten at the new stamp
    ctx = await _step(session, shop.id, platform, [START + timedelta(days=39)])
    assert ctx["windows"]["full"] is True
    assert len(await _windows(session, shop.id)) == full
    assert await _stamps(session, shop.id) == {mw.WINDOWS_STAMP}
    assert await _baselines(session, shop.id) != {}
    # (b) the next run takes the changed-days path
    ctx = await _step(session, shop.id, platform, [START + timedelta(days=39)])
    assert ctx["windows"]["full"] is False
    assert ctx["windows"]["window_end_days"] == {"7": 1, "30": 1, "90": 1}
    assert await _stamps(session, shop.id) == {mw.WINDOWS_STAMP}


async def test_old_rows_and_no_changed_day_still_rebuild(session):
    shop = await _shop(session)
    await _seed(session, shop.id, days=40)
    await mw.rebuild_shop(session, shop.id, "shopee")
    await _age(session, shop.id)
    ctx = await _step(session, shop.id, "shopee")
    assert ctx["windows"]["full"] is True
    assert await _stamps(session, shop.id) == {mw.WINDOWS_STAMP}


async def test_a_shop_with_no_windows_behaves_as_before(session):
    shop = await _shop(session)
    await _seed(session, shop.id, days=40)
    ctx = await _step(session, shop.id, "shopee")  # (c) no changed day: nothing
    assert "windows" not in ctx and await _windows(session, shop.id) == {}
    ctx = await _step(session, shop.id, "shopee", [START + timedelta(days=39)])
    assert ctx["windows"]["full"] is False
    assert {k[1] for k in await _windows(session, shop.id)} == {START + timedelta(days=39)}


async def test_a_failing_rebuild_is_logged_and_the_chain_goes_on(session, monkeypatch, caplog):
    shop = await _shop(session)
    await _seed(session, shop.id, days=40)
    await mw.rebuild_shop(session, shop.id, "shopee")
    await _age(session, shop.id)

    async def boom(*a, **k):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(mw, "rebuild_shop", boom)
    with caplog.at_level(logging.ERROR):
        ctx = await _step(session, shop.id, "shopee", [START])
    assert "windows" in ctx["steps"] and "windows" not in ctx
    assert any("shop_chain_metric_windows_failed" in r.getMessage() for r in caplog.records)
    assert "synthetic failure" not in caplog.text
    ran: list[str] = []

    async def later(_factory, _ctx, _now):
        ran.append("data_check")

    await shop_chain.run_step(
        "data_check", _Factory(session), ctx, now=datetime.now(UTC), step_fns={"data_check": later}
    )
    assert ran == ["data_check"]  # the chain's next step still runs
    assert await _stamps(session, shop.id) == {"2026-12-23.1"}  # retried next run
