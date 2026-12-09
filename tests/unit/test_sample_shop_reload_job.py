"""b5: the sample shop reloads itself every night (no CLI).

``juli_backend.sample_shop_reload`` (beat 17:30 UTC = 00:30 GMT+7) moves the sample shop's
30-day window to end yesterday (GMT+7): the old window's generated rows go (no stale line), the
reviewers' cards stay, a second run the same day does nothing, and any shop that is not THE sample
shop (kind 'sample', reserved range, no credential, not a forbidden id) is refused with nothing
written. SQLite here (the Python guards and ``reset.replace_generated``); on Postgres the job
deletes through ``public.sample_shop_replace_generated`` (migration 150,
``tests/unit/test_sample_shop_reload_migration.py``)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta

import pytest
from celery.schedules import crontab
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.models.models import Shop
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.sample_shop import loader, reload
from juli_backend.services.sample_shop.generator import DAYS, generate

END = date(2026, 11, 10)
NOW = datetime(2026, 11, 11, 3, 0)  # naive UTC = 10:00 GMT+7 the day after END
LATER = NOW + timedelta(days=3)  # yesterday (GMT+7) = END + 3
FORBIDDEN = uuid.UUID("2b1da87b-d0a8-46a6-b3c6-2132be0b5f4f")


async def _loaded(engine):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    report = await loader.load(factory, generate(END), now=NOW)
    return factory, report.shop_id


async def _days(factory, shop_id) -> set[date]:
    async with factory() as session:
        rows = await session.scalars(
            select(ShopeeShopMetricsDaily.day).where(ShopeeShopMetricsDaily.shop_id == shop_id)
        )
        return set(rows.all())


async def _line_days(factory, shop_id) -> set[date]:
    async with factory() as session:
        rows = await session.scalars(
            select(ShopeeOrderLine.day).where(ShopeeOrderLine.shop_id == shop_id)
        )
        return set(rows.all())  # the stored GMT+7 day of ordered_at


async def _count(factory, model, shop_id) -> int:
    async with factory() as session:
        return int(
            await session.scalar(
                select(func.count()).select_from(model).where(model.shop_id == shop_id)
            )
            or 0
        )


def test_the_target_end_date_is_yesterday_in_gmt7():
    assert reload.target_end_date(datetime(2026, 12, 7, 17, 30)) == date(2026, 12, 7)
    assert reload.target_end_date(datetime(2026, 12, 7, 16, 59)) == date(2026, 12, 6)


async def test_a_reload_to_a_later_end_date_leaves_exactly_the_new_30_days(engine):
    factory, sid = await _loaded(engine)
    assert max(await _line_days(factory, sid)) == END

    report = await reload.reload_sample_shop(factory, now=LATER)

    new_end = END + timedelta(days=3)
    window = {new_end - timedelta(days=i) for i in range(DAYS)}
    assert (report.status, report.shop_id, report.end_date) == ("reloaded", sid, new_end)
    assert report.days_materialized == DAYS and report.stored > 0
    assert await _days(factory, sid) == window
    lines = await _line_days(factory, sid)
    assert lines and lines <= window, sorted(lines - window)


async def test_a_second_run_the_same_day_does_nothing(engine):
    factory, sid = await _loaded(engine)
    first = await reload.reload_sample_shop(factory, now=LATER)
    assert first.status == "reloaded"
    lines = await _count(factory, ShopeeOrderLine, sid)

    again = await reload.reload_sample_shop(factory, now=LATER + timedelta(hours=2))

    assert (again.status, again.shop_id, again.stored, again.deleted) == ("current", sid, 0, 0)
    assert await _count(factory, ShopeeOrderLine, sid) == lines


async def test_a_shop_loaded_through_yesterday_is_already_current(engine):
    factory, sid = await _loaded(engine)
    report = await reload.reload_sample_shop(factory, now=NOW)
    assert (report.status, report.end_date) == ("current", END)


async def test_the_reviewers_cards_survive_a_reload(engine):
    factory, sid = await _loaded(engine)
    async with factory() as session:
        before = set(
            await session.scalars(select(ShopProposal.id).where(ShopProposal.shop_id == sid))
        )
    assert before

    await reload.reload_sample_shop(factory, now=LATER)

    async with factory() as session:
        after = set(
            await session.scalars(select(ShopProposal.id).where(ShopProposal.shop_id == sid))
        )
    assert after == before


async def _assert_refused_and_untouched(factory, sid, match: str) -> None:
    lines = await _count(factory, ShopeeOrderLine, sid)
    days = await _days(factory, sid)
    report = await reload.reload_sample_shop(factory, now=LATER)
    assert report.status == "refused" and report.stored == 0 and report.deleted == 0
    assert match in report.reason
    assert await _count(factory, ShopeeOrderLine, sid) == lines
    assert await _days(factory, sid) == days


async def test_a_shop_that_is_not_tagged_sample_is_refused_and_untouched(engine):
    factory, sid = await _loaded(engine)
    async with factory() as session:
        shop = await session.get(Shop, sid)
        assert shop is not None
        shop.kind = "real"
        await session.commit()
    await _assert_refused_and_untouched(factory, sid, "no sample shop")


async def test_a_sample_shop_with_a_credential_is_refused_and_untouched(engine):
    from juli_backend.models.ingest import IngestToken

    factory, sid = await _loaded(engine)
    async with factory() as session:
        session.add(
            IngestToken(
                shop_id=sid,
                token_hash="0" * 64,
                platform="shopee",
                created_at=NOW,
                expires_at=NOW + timedelta(days=30),
            )
        )
        await session.commit()
    await _assert_refused_and_untouched(factory, sid, "credential")


async def test_a_sample_shop_outside_the_reserved_range_is_refused_and_untouched(engine):
    factory, sid = await _loaded(engine)
    async with factory() as session:
        shop = await session.get(Shop, sid)
        assert shop is not None
        shop.shopee_shop_id = "123456789"
        await session.commit()
    await _assert_refused_and_untouched(factory, sid, "no sample shop")


async def test_a_forbidden_shop_is_refused_even_when_tagged_sample(engine):
    from juli_backend.database import User

    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        user = User(id=uuid.uuid4(), phone=None)
        session.add(user)
        await session.flush()
        session.add(
            Shop(
                id=FORBIDDEN,
                user_id=user.id,
                shop_name="x",
                platform="shopee",
                shopee_shop_id=str(loader.SAMPLE_SHOPEE_SHOP_ID),
                kind="sample",
            )
        )
        await session.commit()
    report = await reload.reload_sample_shop(factory, now=LATER)
    assert report.status == "refused" and "never written" in report.reason
    assert await _count(factory, ShopeeOrderLine, FORBIDDEN) == 0


async def test_two_sample_shops_in_the_range_are_refused(engine):
    factory, sid = await _loaded(engine)
    async with factory() as session:
        other = await session.get(Shop, sid)
        assert other is not None
        from juli_backend.database import User

        user = User(id=uuid.uuid4(), phone=None)
        session.add(user)
        await session.flush()
        session.add(
            Shop(
                user_id=user.id,
                shop_name="y",
                platform="shopee",
                shopee_shop_id=str(loader.SAMPLE_SHOPEE_SHOP_ID_MAX),
                kind="sample",
            )
        )
        await session.commit()
    await _assert_refused_and_untouched(factory, sid, "2 sample shops")


async def test_a_postgres_refusal_from_the_owner_function_writes_nothing(engine, monkeypatch):
    """The Postgres path: the function raises (no sample shop / credential / ...) -> refused."""
    factory, sid = await _loaded(engine)

    async def refuse(_factory, *, delete: bool):
        raise loader.SampleShopRefused("sample shop reload refused: a credential")

    async def postgres(_factory) -> bool:
        return True

    monkeypatch.setattr(reload, "_uses_owner_function", postgres)
    monkeypatch.setattr(reload, "_call_owner_function", refuse)
    await _assert_refused_and_untouched(factory, sid, "credential")


def test_the_beat_entry_runs_daily_at_1730_utc_and_the_task_is_registered():
    from juli_backend.workers import tasks
    from juli_backend.workers.celery_app import celery_app
    from juli_backend.workers.tasks import sample_shop_reload

    entry = celery_app.conf.beat_schedule["sample-shop-reload"]
    assert entry["task"] == sample_shop_reload.SAMPLE_SHOP_RELOAD_TASK
    assert entry["task"] == "juli_backend.sample_shop_reload"
    assert entry["schedule"] == crontab(hour=17, minute=30)
    assert "sample_shop_reload" in tasks.__all__
    assert "juli_backend.sample_shop_reload" in celery_app.tasks


def test_the_task_runs_the_job_and_returns_its_counts(monkeypatch):
    from juli_backend.workers.tasks import sample_shop_reload

    seen: list[object] = []

    async def fake(factory, *, now=None):
        seen.append(factory)
        return reload.ReloadReport(status="current", shop_id=None, end_date=END)

    monkeypatch.setattr(sample_shop_reload, "ensure_worker_session_factory", lambda _url: "F")
    monkeypatch.setattr(sample_shop_reload, "get_async_database_url", lambda: "url")
    monkeypatch.setattr(sample_shop_reload.reload, "reload_sample_shop", fake)
    out = sample_shop_reload.sample_shop_reload.run()
    assert seen == ["F"]
    assert out["status"] == "current" and out["end_date"] == END.isoformat()


@pytest.mark.parametrize(
    "module", ["generator", "decisions", "reset"], ids=lambda name: f"scripts.{name}"
)
def test_the_cli_modules_are_the_backend_modules(module):
    """The CLI calls the same code the job runs (one implementation, no copy)."""
    import importlib

    cli = importlib.import_module(f"scripts.sample_shop.{module}")
    backend = importlib.import_module(f"juli_backend.services.sample_shop.{module}")
    assert cli is backend


def test_the_cli_loader_runs_the_backend_load():
    from scripts.sample_shop import loader as cli

    assert cli.load is loader.load and cli.check_target is loader.check_target
    assert cli.SampleShopRefused is loader.SampleShopRefused


async def test_a_sample_shop_holding_connector_data_is_refused_and_untouched(engine):
    """Spoofing guard (``juli_app`` may UPDATE ``shops``): a real shop retagged sample with a
    reserved id still holds the payloads its Connector posted (``token_id`` set; the loader
    always posts NULL). The Python find path refuses it, as migration 150's function does."""
    from sqlalchemy import update

    from juli_backend.models.ingest import IngestRawPayload

    factory, sid = await _loaded(engine)
    async with factory() as session:
        one = await session.scalar(
            select(IngestRawPayload.id).where(IngestRawPayload.shop_id == sid).limit(1)
        )
        await session.execute(
            update(IngestRawPayload).where(IngestRawPayload.id == one).values(token_id=uuid.uuid4())
        )
        await session.commit()
    await _assert_refused_and_untouched(factory, sid, "Connector data")


def test_check_target_refuses_connector_data():
    with pytest.raises(loader.SampleShopRefused) as excinfo:
        loader.check_target(
            uuid.uuid4(),
            platform="shopee",
            shopee_shop_id=str(loader.SAMPLE_SHOPEE_SHOP_ID),
            has_credentials=False,
            has_connector_data=True,
        )
    assert "Connector data" in str(excinfo.value)


async def test_a_refusal_after_the_delete_is_reported_apart_and_logged_as_an_error(
    engine, monkeypatch, caplog
):
    """The delete commits before the ingest: a refusal after it leaves the shop emptied, so the
    report says so (``refused_after_delete``) and the log is an ERROR with the counts."""
    import logging

    factory, sid = await _loaded(engine)

    async def gateway_refuses(*_args, **_kwargs):
        raise loader.SampleShopRefused("gateway refused shop_overview: invalid []")

    monkeypatch.setattr(loader, "_ingest_all", gateway_refuses)
    with caplog.at_level(logging.WARNING, logger=reload.__name__):
        report = await reload.reload_sample_shop(factory, now=LATER)

    assert report.status == "refused_after_delete" and report.deleted > 0
    assert "gateway refused" in report.reason
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert f"deleted={report.deleted}" in errors[0].getMessage()


async def test_a_crash_after_the_delete_is_logged_as_an_error_and_raised(
    engine, monkeypatch, caplog
):
    import logging

    factory, _sid = await _loaded(engine)

    async def crashes(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(loader, "_ingest_all", crashes)
    with caplog.at_level(logging.WARNING, logger=reload.__name__):
        with pytest.raises(RuntimeError) as excinfo:
            await reload.reload_sample_shop(factory, now=LATER)

    assert str(excinfo.value) == "boom"
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and "refused_after_delete" in errors[0].getMessage()
    assert "deleted=" in errors[0].getMessage()


async def test_a_run_already_in_progress_is_skipped_and_writes_nothing(engine, monkeypatch):
    """Two workers (a beat duplicate, a retry) never reload at once: the run lock is taken
    before anything is read; the loser writes nothing."""
    factory, sid = await _loaded(engine)

    async def held(_factory):
        return False, None

    monkeypatch.setattr(reload, "_try_run_lock", held)
    lines = await _count(factory, ShopeeOrderLine, sid)
    report = await reload.reload_sample_shop(factory, now=LATER)
    assert (report.status, report.stored, report.deleted) == ("busy", 0, 0)
    assert await _count(factory, ShopeeOrderLine, sid) == lines


def test_the_run_lock_key_differs_from_the_functions_lock_key():
    """Same key would self-deadlock: the run holds its lock while the function waits on its own."""
    assert reload.RUN_LOCK_KEY == 0x6A6C2D736D70726E
    assert reload.RUN_LOCK_KEY != 0x6A6C2D736D70666E


async def test_the_postgres_delete_names_the_shop_it_found_and_its_count_survives_a_mismatch(
    engine, monkeypatch
):
    """L2 (migration 150 ``p_expected``): the delete call passes the id the find returned, and
    the rows it deleted are recorded BEFORE the identity check, so a mismatch after a delete is
    reported as ``refused_after_delete`` with its count, never as a clean refusal."""
    factory, sid = await _loaded(engine)
    calls: list[tuple[bool, uuid.UUID | None]] = []
    other = uuid.uuid4()

    async def owner_function(_factory, *, delete: bool, expected: uuid.UUID | None = None):
        calls.append((delete, expected))
        return (other, 5) if delete else (sid, 0)

    async def postgres(_factory) -> bool:
        return True

    monkeypatch.setattr(reload, "_uses_owner_function", postgres)
    monkeypatch.setattr(reload, "_call_owner_function", owner_function)
    report = await reload.reload_sample_shop(factory, now=LATER)

    assert calls == [(False, None), (True, sid)]
    assert (report.status, report.deleted) == ("refused_after_delete", 5)
    assert "found another shop" in report.reason


async def test_the_preview_reads_what_tonights_run_would_replace_and_writes_nothing(engine):
    """batch 8 DATAJOB: ``fasttrack/bin/dryrun_job.py sample_shop_reload`` runs this read path in
    a read-only transaction. It finds THE sample shop with the run's own rules, says whether the
    window is stale and counts the generated rows the delete would remove; no row changes."""
    factory, sid = await _loaded(engine)
    lines = await _count(factory, ShopeeOrderLine, sid)
    async with factory() as session:
        stale = await reload.preview(session, now=LATER)
        current = await reload.preview(session, now=NOW)
        await session.rollback()

    assert (stale.shop_id, stale.last_day, stale.end_date) == (sid, END, END + timedelta(days=3))
    assert stale.stale is True and stale.generated_rows >= lines > 0
    assert (current.stale, current.end_date) == (False, END)
    assert await _count(factory, ShopeeOrderLine, sid) == lines


async def test_the_preview_refuses_a_shop_that_is_not_the_sample_shop(engine):
    factory, sid = await _loaded(engine)
    async with factory() as session:
        shop = await session.get(Shop, sid)
        assert shop is not None
        shop.kind = "real"
        await session.commit()
    async with factory() as session:
        with pytest.raises(loader.SampleShopRefused) as excinfo:
            await reload.preview(session, now=LATER)
    assert "no sample shop in the reserved range" in str(excinfo.value)
