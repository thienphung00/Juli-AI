"""r4 (30/11): the daily learning job.

1. Shop choice: the real shop's kind is read inside its own shop scope. It was read once for every
   shop outside any scope; as the worker role, RLS on ``shops`` returned no row, so no shop was
   ever learned (nightly summary ``learning_shops 0``).
2. Isolation: one change set that fails in the running Thực tế, and later steps that fail, never
   lose the other sets' actuals. They are committed by the checkpoint and the measurements read
   them back. Failures are counted per step and logged with type, step and frames, never text.

SQLite; synthetic ids and numbers only."""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal as D

from sqlalchemy import event

from juli_backend.models.card_events import EVENT_EXECUTED
from juli_backend.models.models import Shop
from juli_backend.models.shopee_metrics import ShopeeProductMetricsDaily, ShopeeShopMetricsDaily
from juli_backend.models.shopee_plans import ShopRecoChangeSet
from juli_backend.services import shopee_reco_learning_daily as daily
from juli_backend.services.ops.overview import ShopListing
from juli_backend.services.shopee_analytics import materialize
from juli_backend.services.shopee_recommendations import isolation, measure, running, service
from tests.support.builders import make_shop, make_user
from tests.unit.test_p100_execution_state import _event
from tests.unit.test_shop_inputs import _proposal
from tests.unit.test_shopee_file_datasets import _shop

START = date(2026, 11, 12)
ITEM, OTHER = "26107129526", "99900000001"
NOW = datetime(2026, 11, 16, 7)

# ------------------------------------------------------------------------------ 1. shop choice


def _listing(shop) -> ShopListing:
    return ShopListing(
        shop_id=shop.id, shop_name="s", tiktok_shop_id=None, is_active=True,
        owner_user_id=uuid.uuid4(), owner_email=None, owner_consent_at=None, platform="shopee",
    )  # fmt: skip


async def test_the_real_shop_is_chosen_with_every_shops_read_inside_its_own_scope(
    session, monkeypatch
):
    real, sample = await _shop(session), await _shop(session)
    sample.kind = "sample"
    await _proposal(session, real, item_id="1", status="executed")
    await _proposal(session, sample, item_id="1", status="executed")
    await session.flush()
    monkeypatch.delenv(daily.ENV_SHOP_IDS, raising=False)

    async def listings(_session):  # the Ops enumeration (SECURITY DEFINER on Postgres)
        return [_listing(real), _listing(sample)]

    scope: list[uuid.UUID] = []
    real_scope = daily.with_shop_scope

    class _Tracked:
        def __init__(self, s, shop_id):
            self.inner, self.shop_id = real_scope(s, shop_id), shop_id

        async def __aenter__(self):
            scope.append(self.shop_id)
            return await self.inner.__aenter__()

        async def __aexit__(self, *exc):
            scope.pop()
            return await self.inner.__aexit__(*exc)

    outside: list[str] = []

    def guard(state):  # RLS on Postgres: a shops read with no shop scope sees no row
        froms = getattr(state.statement, "get_final_froms", lambda: [])()
        if state.is_select and Shop.__table__ in froms and not scope:
            outside.append(str(state.statement)[:60])

    monkeypatch.setattr(daily, "list_shops", listings)
    monkeypatch.setattr(daily, "with_shop_scope", _Tracked)
    event.listen(session.sync_session, "do_orm_execute", guard)
    try:
        chosen = await daily.pilot_shop_ids(session)
    finally:
        event.remove(session.sync_session, "do_orm_execute", guard)
    assert outside == []
    assert chosen == [real.id]  # the sample shop stays out by design


async def test_a_failing_shop_is_logged_with_type_step_and_frames_never_its_text(
    monkeypatch, caplog
):
    shops = [uuid.UUID(int=1), uuid.UUID(int=2)]

    class _S:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def commit(self):
            return None

    class _Scope:
        def __init__(self, *_a):
            pass

        async def __aenter__(self):
            return None

        async def __aexit__(self, *exc):
            return None

    ran: list[uuid.UUID] = []

    async def run_learning(_s, shop_id, **_kw):
        if shop_id == shops[0]:
            raise RuntimeError("secret 123456")
        ran.append(shop_id)
        return measure.LearningReport()

    async def ids(_s):
        return list(shops)

    async def none(*_a, **_k):
        return []

    monkeypatch.setattr(daily, "pilot_shop_ids", ids)
    monkeypatch.setattr(daily, "materialized_shop_ids", none)
    monkeypatch.setattr(daily, "with_shop_scope", _Scope)
    monkeypatch.setattr(daily.measure, "run_learning", run_learning)
    with caplog.at_level(logging.ERROR, logger=daily.__name__):
        summary = await daily.run_daily_learning(lambda: _S(), now=NOW)
    assert ran == [shops[1]] and (summary.shops, summary.failed) == (2, 1)
    (line,) = [r.getMessage() for r in caplog.records if "learning_shop_failed" in r.getMessage()]
    assert "type=RuntimeError step=run_learning at " in line
    assert "test_r4_learning_isolation.py" not in line  # package frames only
    assert "123456" not in line and "secret" not in line


# ------------------------------------------------------------------------------- 2. isolation


async def _seed(session, sid, first: date, last: date) -> None:
    d = first
    while d <= last:
        session.add(
            ShopeeShopMetricsDaily(
                shop_id=sid, day=d, order_type="confirmed", gmv=D(500_000), orders=10,
                profit=D(50_000), ads_spend=D(0), complete=True,
                buyer_paid_known=D(450_000), line_gmv=D(500_000),
                # built by the current rule: the job's outdated rebuild leaves these days alone
                detail={materialize.ROWS_VERSION_KEY: materialize.ROWS_VERSION},
            )
        )  # fmt: skip
        for item in (ITEM, OTHER):
            session.add(
                ShopeeProductMetricsDaily(
                    shop_id=sid, day=d, order_type="confirmed", item_id=item, gmv=D(100_000),
                    orders=2, profit=D(25_000), ads_spend=D(5_000), source="order_lines",
                )
            )  # fmt: skip
        d += timedelta(days=1)
    await session.flush()


async def _set(session, sid, product: str) -> ShopRecoChangeSet:
    start = datetime(2026, 11, 12, 9)
    cs = ShopRecoChangeSet(
        id=uuid.uuid4(), shop_id=sid, scope="product", product_id=product,
        executed_on=start.date(), started_at=start, card_ids=[str(uuid.uuid4())],
        window_days=7, window_source="auto", status="measuring", with_shop_wide=False,
        predicted={}, created_at=start, updated_at=start,
    )  # fmt: skip
    session.add(cs)
    await session.flush()
    # owner 2026-12-01: a set is measured only from a confirmed start, so its card has one: a
    # change of a kind without a Connector reading starts at "Đã làm" (this was
    # affiliate_commission until owner #270, which makes the commission wait for a reading)
    change = {"change": {"change_kind": "add_on"}}
    await _event(session, sid, uuid.UUID(cs.card_ids[0]), EVENT_EXECUTED, start, change)
    return cs


async def test_one_failing_set_and_failing_later_steps_keep_the_other_sets_actuals(
    session, monkeypatch, caplog
):
    user = await make_user(session)
    shop = await make_shop(session, user, platform="shopee")
    sid = shop.id
    await _seed(session, sid, START - timedelta(days=10), START + timedelta(days=3))
    good, bad = await _set(session, sid, ITEM), await _set(session, sid, OTHER)
    good_card, bad_card, bad_id = good.card_ids[0], bad.card_ids[0], bad.id
    await session.commit()

    real_actual_for = running.actual_for

    async def actual_for(s, shop_id, *, product_id, **kw):
        if product_id == OTHER:
            raise ValueError("value zyxwv of a client row")
        return await real_actual_for(s, shop_id, product_id=product_id, **kw)

    async def boom(*_a, **_k):
        raise RuntimeError("later step qrstuv")

    monkeypatch.setattr(running, "actual_for", actual_for)
    monkeypatch.setattr(measure, "read_plan_totals", boom)
    monkeypatch.setattr(measure.store, "save_calibrations", boom)
    checkpoints: list[int] = []

    async def checkpoint():  # the daily job's: commit (the shop scope is a no-op on SQLite)
        checkpoints.append(1)
        await session.commit()

    with caplog.at_level(logging.WARNING, logger=isolation.__name__):
        report = await measure.run_learning(session, sid, now=NOW, checkpoint=checkpoint)
    # whatever the end of the shop's run does, the measured actuals were already committed
    await session.rollback()
    session.expire_all()

    assert checkpoints == [1]
    assert report.failures.by_step == {
        "refresh_actuals": 1,
        "read_plan_totals": 1,
        "save_calibrations": 1,
    }
    assert report.json()["failed"] == 3
    lines = [r.getMessage() for r in caplog.records if isolation.FAILED in r.getMessage()]
    assert any(
        f"type=ValueError step=refresh_actuals item={bad_id} at " in m
        and "running.py" in m  # where the set failed, as a package frame
        for m in lines
    )
    assert all("zyxwv" not in m and "qrstuv" not in m for m in lines)

    # what the job wrote is what the measurements read back
    states = await service.measurement_states(
        session, sid, [uuid.UUID(good_card), uuid.UUID(bad_card)]
    )
    actual = states[good_card]["actual"]
    assert actual["days_measured"] == 4 and actual["metrics"]["gmv"]["thuc_te"] == 400_000
    assert states[good_card]["label"] == actual["label"]
    assert states[bad_card]["actual"] is None
    stored = await session.get(ShopRecoChangeSet, good.id)
    assert stored is not None and stored.result["actual"] == actual


async def test_a_failed_savepoint_reloads_what_it_expired(session):
    user = await make_user(session)
    shop = await make_shop(session, user, platform="shopee")
    cs = await _set(session, shop.id, ITEM)
    await session.commit()

    async def change_then_fail() -> None:
        cs.result = {"half": "written"}
        await session.flush()
        raise RuntimeError("x")

    failures = isolation.Failures()
    ok, _ = await isolation.isolated(
        session, failures, "step", change_then_fail, shop_id=shop.id, item=cs.id
    )
    assert ok is False and failures.by_step == {"step": 1}
    # reloaded, not expired: reading it later in async code never lazy-loads (MissingGreenlet)
    assert "result" in cs.__dict__ and cs.result is None
