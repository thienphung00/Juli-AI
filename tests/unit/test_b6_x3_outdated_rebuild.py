"""B6-7 (batch 6, T6-D): the ROWS_VERSION rebuild runs for TikTok days too. Synthetic ids only."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from juli_backend.services import shopee_reco_learning_daily as daily
from juli_backend.services.shopee_analytics import materialize
from juli_backend.workers.tasks import shop_ingestion
from tests.unit.test_shopee_file_datasets import _shop
from tests.unit.test_w3_t1_tiktok_layer4 import D1, D2, D4, seed_tiktok_shop


async def test_the_outdated_rebuild_shop_list_has_both_platforms(session):
    shopee, tiktok = await _shop(session), await seed_tiktok_shop(session)
    await session.flush()
    ids = await daily.materialized_shop_ids(session)
    assert shopee.id in ids and tiktok.id in ids


async def test_the_daily_job_rebuilds_a_tiktok_shop_marked_outdated(session, monkeypatch):
    # after_ingest marks a TikTok long run's older days outdated; the daily pass must pick them up
    shop = await seed_tiktok_shop(session)
    await materialize.backfill_shop(session, shop.id)
    monkeypatch.setattr(materialize, "HOOK_MAX_DAYS", 2)
    await materialize.after_ingest(
        session, shop.id, platform="tiktok", dataset="analytics", start=D1, end=D4
    )
    assert await materialize.outdated_days(session, shop.id) == [D1, D2]
    assert await materialize.rebuild_outdated(session, shop.id) == 2
    assert await materialize.outdated_days(session, shop.id) == []


async def test_the_tiktok_nightly_also_rebuilds_outdated_days(monkeypatch):
    calls: list[tuple[str, uuid.UUID]] = []
    shop = SimpleNamespace(shop_id=uuid.UUID(int=7))

    class _Session:
        def __init__(self):
            self.info: dict = {}  # data_version.bump_after_commit parks its bumps here

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def commit(self):
            return None

        async def rollback(self):
            return None

    class _Scope:
        def __init__(self, *_a):
            pass

        async def __aenter__(self):
            return None

        async def __aexit__(self, *exc):
            return None

    async def enumerate_shops(_s):
        return [shop]

    async def rebuild(_s, shop_id, *, today):
        calls.append(("recent", shop_id))
        return 3

    async def outdated(_s, shop_id):
        calls.append(("outdated", shop_id))
        return 2

    import juli_backend.database.tenant_context as tc

    monkeypatch.setattr(tc, "with_sticky_shop_scope", lambda s, i: _Scope(s, i))
    monkeypatch.setattr(materialize, "rebuild_outdated", outdated)
    days = await shop_ingestion.run_layer4_rebuild_fanout(
        lambda: _Session(),
        enumerate_fn=enumerate_shops,
        rebuild_fn=rebuild,
        now=datetime(2026, 12, 7, tzinfo=UTC),
    )
    assert [c[0] for c in calls] == ["recent", "outdated"]
    assert days == 5


async def test_a_failing_outdated_pass_never_stops_the_next_shop_or_undoes_the_recent_rebuild(
    monkeypatch,
):
    shops = [SimpleNamespace(shop_id=uuid.UUID(int=i)) for i in (1, 2)]
    log: list[str] = []

    class _Session:
        def __init__(self):
            self.info: dict = {}  # data_version.bump_after_commit parks its bumps here

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def commit(self):
            log.append("commit")

        async def rollback(self):
            log.append("rollback")

    class _Scope:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *exc):
            return None

    async def enumerate_shops(_s):
        return shops

    async def rebuild(_s, shop_id, *, today):
        log.append(f"recent:{shop_id.int}")
        return 3

    async def outdated(_s, shop_id):
        log.append(f"outdated:{shop_id.int}")
        if shop_id.int == 1:
            raise RuntimeError("boom")
        return 2

    import juli_backend.database.tenant_context as tc

    monkeypatch.setattr(tc, "with_sticky_shop_scope", lambda s, i: _Scope())
    monkeypatch.setattr(materialize, "rebuild_outdated", outdated)
    days = await shop_ingestion.run_layer4_rebuild_fanout(
        lambda: _Session(),
        enumerate_fn=enumerate_shops,
        rebuild_fn=rebuild,
        now=datetime(2026, 12, 7, tzinfo=UTC),
    )
    assert log == [
        "recent:1", "commit", "outdated:1", "rollback",
        "recent:2", "commit", "outdated:2", "commit",
    ]  # fmt: skip
    assert days == 3 + 3 + 2
