"""`fasttrack/bin/dryrun_job.py` (W49 A4): a read-only dry run that never writes.

The Postgres cases run against the LOCAL throwaway database standing in for prod
(`fasttrack/bin/pg-test.sh tests/unit/test_dryrun_job.py`); they skip without one. They prove
the three exit-1 cases (0 rows, limit, write attempt) and that a write is rejected, not merely
rolled back.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("dryrun_job", REPO / "fasttrack/bin/dryrun_job.py")
dryrun = importlib.util.module_from_spec(_spec)
sys.modules["dryrun_job"] = dryrun
_spec.loader.exec_module(dryrun)

PG_URL = os.environ.get("DATABASE_URL", "").strip()
requires_postgres = pytest.mark.skipif(
    not PG_URL.startswith("postgresql"), reason="DATABASE_URL is not set to a Postgres instance"
)

# With DATABASE_URL set, the session's first test pays the shared migrate-to-head.
pytestmark = pytest.mark.timeout(300)

A, B = uuid.uuid4(), uuid.uuid4()


async def _two_shops(_session):
    return [A, B]


async def _nothing(_session):
    return []


async def _writes(session):
    await session.execute(text("CREATE TEMP TABLE dryrun_probe (x int)"))
    await session.execute(text("INSERT INTO dryrun_probe VALUES (1)"))
    return [A]


async def _commits_then_writes(session):
    await session.commit()  # a read path that ends the transaction must not get a writable one
    await session.execute(text("CREATE TABLE public.dryrun_probe_after_commit (x int)"))
    return [A]


async def _slow(session):
    await session.execute(text("SELECT pg_sleep(3)"))
    return [A]


def test_known_jobs_are_registered_celery_tasks():
    from juli_backend.workers.celery_app import celery_app

    importlib.import_module("juli_backend.workers.tasks")  # registers every task module

    assert set(dryrun.JOBS) <= set(celery_app.tasks)


def test_short_job_names_resolve():
    assert dryrun.resolve_job("shop_history_extend") == "juli_backend.shop_history_extend"
    assert dryrun.resolve_job("no_such_job") is None


def test_unknown_job_is_a_usage_error(capsys):
    assert dryrun.main(["no_such_job"]) == 2
    assert "unknown job" in capsys.readouterr().err


def test_dsn_file_is_validated_and_never_printed(tmp_path, capsys):
    secret = "postgresql://reader:s3cret-pw@db.example.invalid:5432/postgres"
    bad = tmp_path / "bad.dsn"
    bad.write_text("not-a-dsn")
    assert dryrun.main(["shop_history_extend", "--dsn-file", str(bad)]) == 2
    good = tmp_path / "good.dsn"
    good.write_text(secret + "\n")
    assert dryrun.read_dsn(good) == secret
    out = capsys.readouterr()
    assert "s3cret-pw" not in out.out + out.err


def test_outcome_lines_carry_counts_and_wall_time():
    lines = dryrun.Outcome(code=0, shops=2, rows=2, seconds=1.234, role="juli_app").lines("j")
    assert "shops: 2" in lines and "wall_seconds: 1.23" in lines and "result: OK" in lines


@requires_postgres
async def test_rows_found_exit_0_as_app_role():
    out = await dryrun.run(PG_URL, _two_shops, full=True, limit_seconds=10)
    assert (out.code, out.shops, out.role) == (0, 2, "juli_app")


@requires_postgres
async def test_shop_filter_counts_that_shop_only():
    out = await dryrun.run(PG_URL, _two_shops, shop=B, limit_seconds=10)
    assert (out.code, out.shops) == (0, 1)


@requires_postgres
async def test_zero_rows_exit_1():
    out = await dryrun.run(PG_URL, _nothing, limit_seconds=10)
    assert (out.code, out.rows) == (1, 0) and "0 rows" in out.reason


@requires_postgres
async def test_write_is_rejected_exit_1():
    out = await dryrun.run(PG_URL, _writes, limit_seconds=10)
    assert out.code == 1 and "write attempted" in out.reason


@requires_postgres
async def test_write_after_a_commit_is_still_rejected():
    out = await dryrun.run(PG_URL, _commits_then_writes, limit_seconds=10)
    assert out.code == 1 and "write attempted" in out.reason
    from sqlalchemy import create_engine

    with create_engine(PG_URL).connect() as conn:
        exists = conn.execute(
            text("SELECT to_regclass('public.dryrun_probe_after_commit') IS NOT NULL")
        ).scalar()
    assert exists is False


@requires_postgres
async def test_limit_stops_the_run_exit_1():
    out = await dryrun.run(PG_URL, _slow, limit_seconds=1)
    assert out.code == 1 and "limit" in out.reason and out.seconds < 3


_FN = dryrun.InlineFn(
    name="enumerate_x",
    body="SELECT s.id FROM public.shops AS s WHERE s.platform = ANY(caps);",
    in_names=("caps",),
    in_types=("text[]",),
    out_names=("out_shop_id",),
)


def test_inline_rewrites_only_the_refused_function():
    sql = "SELECT out_shop_id FROM public.enumerate_x($1::VARCHAR[]) JOIN public.other($2)"
    rewritten, used = dryrun.inline_calls(sql, {"enumerate_x": _FN})
    assert used == ["enumerate_x"]
    assert "CAST($1::VARCHAR[] AS text[]) AS caps" in rewritten
    assert "AS enumerate_x(out_shop_id)" in rewritten and "public.other($2)" in rewritten
    assert "public.enumerate_x(" not in rewritten


def test_inline_refuses_positional_bodies_and_wrong_arity():
    positional = dryrun.InlineFn("f", "SELECT $1", ("a",), ("int",), ("o",))
    assert positional.subquery(["1"]) is None
    assert _FN.subquery([]) is None


@requires_postgres
async def test_inlined_enumeration_returns_what_the_function_returns():
    """Prod's read-only role may not EXECUTE enumerate_*; the inlined stored body must agree."""
    from sqlalchemy.ext.asyncio import create_async_engine

    from juli_backend.core.config.runtime import async_database_url

    engine = create_async_engine(async_database_url(PG_URL))
    try:
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        dryrun._NOT_EXECUTABLE_SQL.replace(
                            "AND NOT has_function_privilege(p.oid, 'EXECUTE')",
                            "AND p.proname IN "
                            "('enumerate_pollable_shops', 'enumerate_history_shops')",
                        )
                    )
                )
            ).all()
            fns = dryrun.parse_inline_fns(list(rows))
            assert set(fns) == {"enumerate_pollable_shops", "enumerate_history_shops"}
            for sql, params in (
                ("SELECT out_shop_id FROM public.enumerate_history_shops()", {}),
                (
                    "SELECT out_shop_id, out_fast_done "
                    "FROM public.enumerate_pollable_shops(:caps, :ex)",
                    {"caps": ["seller_connect", "production_read"], "ex": ""},
                ),
            ):
                direct = (await conn.execute(text(sql), params)).all()
                inlined_sql, used = dryrun.inline_calls(sql, fns)
                assert used
                assert (await conn.execute(text(inlined_sql), params)).all() == direct
    finally:
        await engine.dispose()


def test_every_discovered_job_is_dry_runnable_or_named_not():
    """Fail-closed like A3: every job discover_jobs() finds has a read path or a reason."""
    from tests.integration.test_jobs_run_as_app_role import discover_jobs

    discovered = discover_jobs()
    missing = sorted(discovered - dryrun.JOBS.keys() - dryrun.NOT_DRY_RUNNABLE.keys())
    assert not missing, f"no dry-run read path and no NOT_DRY_RUNNABLE reason: {missing}"
    assert not dryrun.JOBS.keys() & dryrun.NOT_DRY_RUNNABLE.keys()
    assert all(reason.strip() for reason in dryrun.NOT_DRY_RUNNABLE.values())
    assert set(dryrun.JOBS) | set(dryrun.NOT_DRY_RUNNABLE) <= discovered


def test_a3_adapters_with_an_enumeration_are_dry_runnable():
    for short in (
        "reap_abandoned_workflow_runs",
        "daily_impact_reader",
        "credential_refresh_beat",
        "shopee_kpi_daily",
    ):
        assert dryrun.resolve_job(short) == f"juli_backend.{short}"


def test_not_dry_runnable_job_prints_its_reason_and_exits_0(tmp_path, capsys):
    name = next(iter(sorted(dryrun.NOT_DRY_RUNNABLE)))
    missing_dsn = tmp_path / "absent.dsn"
    assert dryrun.main([name, "--dsn-file", str(missing_dsn)]) == 0
    out = capsys.readouterr().out
    assert f"not dry-runnable: {dryrun.NOT_DRY_RUNNABLE[name]}" in out


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql://reader:s3cret-pw@db.example.invalid:notaport/postgres",  # engine build
        "postgresql://reader:s3cret-pw@127.0.0.1:1/postgres",  # connect refused
    ],
)
def test_bad_dsn_exits_1_with_type_and_sqlstate_only(tmp_path, capfd, dsn):
    path = tmp_path / "ro.dsn"
    path.write_text(dsn)
    assert (
        dryrun.main(["shop_history_extend", "--dsn-file", str(path), "--limit-seconds", "5"]) == 1
    )
    captured = capfd.readouterr()
    text_out = captured.out + captured.err
    assert "s3cret-pw" not in text_out and "reader@" not in text_out
    assert "Traceback" not in text_out
    assert "result: FAIL - error " in captured.out and "sqlstate=" in captured.out


@requires_postgres
@pytest.mark.parametrize("job", sorted(dryrun.JOBS))
async def test_every_read_path_runs_read_only_without_error(job):
    """Each read path runs in the read-only transaction: rows found or 0 rows, never an error
    (a write would be SQLSTATE 25006, a wrong signature a TypeError)."""
    out = await dryrun.run(PG_URL, dryrun.JOBS[job], limit_seconds=30)
    assert out.code in (0, 1) and not out.reason.startswith(("error", "write", "limit")), out


@pytest.mark.parametrize("switch", ["true", None])
async def test_chain_catchup_also_reports_the_extra_rederive_per_shop(monkeypatch, switch):
    """t6a (coordinator ruling 2026-12-30): the catch-up's read path also counts what its gold
    step's extra re-derive would restore, per Shopee catch-up shop, as "rederive: N days / M
    keys (names)" (key names only: no value, no shop id). A close-rules-only shop runs no gold
    step and is not counted. MED-2 / S1 (D684): reported whether the owner's switch is on or off
    (the note is what the owner approves)."""
    import contextlib
    from datetime import date

    from juli_backend.database import tenant_context
    from juli_backend.jobs import shop_chain
    from juli_backend.services.ingest import extra_rederive

    full, close_only, tiktok = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    async def plan(_session, *, now):
        return [
            (full, "shopee", shop_chain.MODE_CATCHUP),
            (close_only, "shopee", shop_chain.MODE_CLOSE_RULES),
            (tiktok, "tiktok", shop_chain.MODE_CATCHUP),
        ]

    asked: list[uuid.UUID] = []

    async def detail(_session, shop_id, *, today):
        asked.append(shop_id)
        return extra_rederive.RederiveResult(
            rows=5,
            days={date(2026, 12, 17), date(2026, 12, 18)},
            keys=8,
            key_names={"returned_sales", "cancelled_orders"},
        )

    @contextlib.asynccontextmanager
    async def no_scope(_session, _shop_id, **_kw):
        yield

    if switch is None:
        monkeypatch.delenv(extra_rederive.ENV_FLAG, raising=False)
    else:
        monkeypatch.setenv(extra_rederive.ENV_FLAG, switch)
    monkeypatch.setattr(shop_chain, "catchup_plan", plan)
    monkeypatch.setattr(extra_rederive, "plan_detail", detail)
    monkeypatch.setattr(tenant_context, "with_shop_scope", no_scope)
    dryrun.NOTES.clear()
    found = await dryrun._chain_catchup(object())
    assert found == [full, close_only, tiktok]  # the entry's own count is unchanged
    assert asked == [full]
    assert dryrun.NOTES == ["rederive shop 1: 2 days / 8 keys (cancelled_orders, returned_sales)"]
    lines = dryrun.Outcome(code=0).lines("juli_backend.shop_chain_catchup")
    assert "rederive shop 1: 2 days / 8 keys (cancelled_orders, returned_sales)" in lines
    assert str(full) not in "\n".join(lines)
