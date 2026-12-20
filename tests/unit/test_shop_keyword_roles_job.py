"""batch-1201-c M2: every enabled keyword gets a role with no manual step.

After the M1 gate no installed Connector triggers role storage until 0.3.38 posts, so the nightly
``shopee-layer4-rebuild`` job stores the missing roles itself (``shop_keywords.role_job``, the
same fixed rules). The tests run the real Celery task on a file SQLite database: no Connector
post, no Ops action. Synthetic values only."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from celery.schedules import crontab
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from juli_backend.database import database as db
from juli_backend.database.database import Base
from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.services.shop_keywords import roles
from juli_backend.services.shopee_analytics import nightly
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks import shopee_layer4_rebuild as task
from tests.support.builders import make_tenant

BEFORE = datetime(2026, 11, 1, 3, 0)
#: keyword -> (pattern, items, enabled, stored role)
SEEDS: dict[str, tuple[str, list[str], bool, str | None]] = {
    "mẫu găng tay": ("brand_type", ["1"], True, None),
    "găng tay cao su": ("type_material", ["1"], True, None),
    "găng tay tắt": ("type_function", ["1"], False, None),
    "găng tay ops": ("common_phrase", ["1"], True, "loai_tru"),
    "găng tay sẵn": ("type_size", ["1"], True, "phu"),
}
EXPECTED = {
    "mẫu găng tay": "thuong_hieu",
    "găng tay cao su": "chinh",
    "găng tay tắt": None,
    "găng tay ops": "loai_tru",
    "găng tay sẵn": "phu",
}
#: the seeds the job must not write: disabled, or with a role already
UNTOUCHED = ("găng tay tắt", "găng tay ops", "găng tay sẵn")


class _Database:
    """A file SQLite database the task can open from its own event loop."""

    def __init__(self, path: Path) -> None:
        self.engine = create_async_engine(
            f"sqlite+aiosqlite:///{path}",
            poolclass=NullPool,
            execution_options={
                "schema_translate_map": {
                    "ops": None,
                    "bronze": None,
                    "gold": None,
                    "silver": None,
                }
            },
        )
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)
        self.writes: list[str] = []

        @event.listens_for(self.engine.sync_engine, "before_cursor_execute")
        def _record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
            if statement.lstrip().split(" ", 1)[0].upper() in ("INSERT", "UPDATE", "DELETE"):
                self.writes.append(statement)

    async def setup(self, shops: int) -> list[uuid.UUID]:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        ids: list[uuid.UUID] = []
        async with self.factory() as session:
            for _ in range(shops):
                _user, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
                for keyword, (pattern, items, enabled, role) in SEEDS.items():
                    session.add(
                        ShopKeywordSeed(
                            id=uuid.uuid4(),
                            shop_id=shop.id,
                            platform="shopee",
                            keyword=keyword,
                            pattern=pattern,
                            item_ids=items,
                            enabled=enabled,
                            role=role,
                            created_at=BEFORE,
                            updated_at=BEFORE,
                        )
                    )
                ids.append(shop.id)
            await session.commit()
        self.writes.clear()
        return ids

    async def seeds(self, shop_id: uuid.UUID) -> dict[str, ShopKeywordSeed]:
        async with self.factory() as session:
            rows = await session.scalars(
                select(ShopKeywordSeed).where(ShopKeywordSeed.shop_id == shop_id)
            )
            return {s.keyword: s for s in rows.all()}

    def roles_of(self, shop_id: uuid.UUID) -> dict[str, str | None]:
        return {k: s.role for k, s in asyncio.run(self.seeds(shop_id)).items()}


@pytest.fixture
def database(tmp_path, monkeypatch):
    made = _Database(tmp_path / "roles.db")
    monkeypatch.setattr(db, "ensure_worker_session_factory", lambda _url: made.factory)
    yield made
    asyncio.run(made.engine.dispose())


def test_the_nightly_task_gives_a_role_with_no_connector_post_and_no_ops_action(database):
    (shop,) = asyncio.run(database.setup(1))
    out = task.shopee_layer4_rebuild()
    assert database.roles_of(shop) == EXPECTED
    assert out["keyword_roles_set"] == 2 and out["keyword_role_shops_failed"] == 0
    assert out["shops"] == 1 and out["failed"] == 0  # the rebuild of the same job still ran


def test_disabled_and_roled_keywords_are_unchanged_and_a_second_run_writes_nothing(database):
    (shop,) = asyncio.run(database.setup(1))
    task.shopee_layer4_rebuild()
    first = asyncio.run(database.seeds(shop))
    for keyword in UNTOUCHED:
        assert first[keyword].updated_at == BEFORE, keyword
        assert first[keyword].role == SEEDS[keyword][3], keyword
    database.writes.clear()
    out = task.shopee_layer4_rebuild()
    assert out["keyword_roles_set"] == 0
    assert [w for w in database.writes if "shop_keyword_seeds" in w] == []
    second = asyncio.run(database.seeds(shop))
    assert {k: (s.role, s.updated_at) for k, s in second.items()} == {
        k: (s.role, s.updated_at) for k, s in first.items()
    }


def test_one_shop_failing_does_not_stop_the_others(database, monkeypatch, caplog):
    shops = sorted(asyncio.run(database.setup(3)), key=str)  # the job walks them in this order
    real = roles.assign_missing

    async def failing(session, shop_id, platform, **kwargs):
        count = await real(session, shop_id, platform, **kwargs)
        if shop_id == shops[0]:  # after its flush: the shop's own writes are rolled back
            raise ValueError("synthetic-secret")
        return count

    monkeypatch.setattr(roles, "assign_missing", failing)
    with caplog.at_level(logging.ERROR):
        out = task.shopee_layer4_rebuild()
    assert out["keyword_role_shops_failed"] == 1 and out["keyword_roles_set"] == 4
    assert database.roles_of(shops[0]) == {k: v[3] for k, v in SEEDS.items()}
    assert database.roles_of(shops[1]) == EXPECTED and database.roles_of(shops[2]) == EXPECTED
    (line,) = [r for r in caplog.records if r.message.startswith("shop_keyword_roles_shop_failed")]
    assert "type=ValueError" in line.message
    assert "synthetic-secret" not in line.message  # type and frames only, never values


def test_a_rebuild_that_fails_never_skips_the_roles(database, monkeypatch):
    (shop,) = asyncio.run(database.setup(1))

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise TimeoutError

    monkeypatch.setattr(nightly, "run_shopee_rebuild", broken)
    with pytest.raises(TimeoutError) as excinfo:
        task.shopee_layer4_rebuild()
    assert excinfo.type is TimeoutError
    assert database.roles_of(shop) == EXPECTED


def test_a_role_step_that_fails_never_stops_the_rebuild(database, monkeypatch, caplog):
    asyncio.run(database.setup(1))
    real = nightly.active_shopee_shops
    calls: list[int] = []

    async def fails_first(session):
        calls.append(1)
        if len(calls) == 1:  # the role step lists the shops first
            raise ValueError("synthetic-secret")
        return await real(session)

    monkeypatch.setattr(nightly, "active_shopee_shops", fails_first)
    with caplog.at_level(logging.ERROR):
        out = task.shopee_layer4_rebuild()
    assert out["shops"] == 1 and "keyword_roles_set" not in out
    assert [r for r in caplog.records if r.message.startswith("shop_keyword_roles_failed")]
    assert "synthetic-secret" not in caplog.text


def test_a_stalled_role_step_is_cut_by_its_own_limit_and_the_rebuild_still_runs(
    database, monkeypatch, caplog
):
    """fix3 B (verify-c3 finding B): the rebuild's own limit starts after the role step, so the
    role step needs its own; a stalled one is cut, logged, and the rebuild runs."""
    asyncio.run(database.setup(1))

    async def stalls(*_args: Any, **_kwargs: Any) -> Any:
        await asyncio.sleep(3600)

    monkeypatch.setattr(task.role_job, "run_assign_roles", stalls)
    monkeypatch.setattr(task, "ROLE_STEP_TIMEOUT_SECONDS", 0.05)
    with caplog.at_level(logging.ERROR):
        out = task.shopee_layer4_rebuild()
    assert out["shops"] == 1 and "keyword_roles_set" not in out  # the rebuild ran
    assert [r for r in caplog.records if r.message.startswith("shop_keyword_roles_timeout")]


def test_the_role_step_limit_leaves_the_rebuild_its_own_time():
    assert 0 < task.ROLE_STEP_TIMEOUT_SECONDS <= 600  # minutes, not the rebuild's hour


async def test_the_nightly_catchup_assigns_the_missing_roles_of_every_shop(monkeypatch):
    """ETL-R2: the roles run every night for every Shopee shop, as the gold step of the 02:00
    GMT+7 catch-up (full or light), before the rebuild; within 24 h of a deploy."""
    import uuid
    from datetime import UTC, datetime

    from juli_backend.services.shop_keywords import roles
    from juli_backend.services.shopee_analytics import nightly
    from juli_backend.workers import shop_chain

    assert celery_app.conf.beat_schedule["shop-chain-catchup"]["schedule"] == crontab(
        hour=19, minute=0
    )
    calls: list[str] = []

    async def assign(session, shop_id, platform, *, now=None):
        calls.append("roles")
        return 0

    async def window(factory, *, today, days, enumerate_fn):
        calls.append("rebuild")
        return type("Report", (), {"failed": 0})()

    monkeypatch.setattr(roles, "assign_missing", assign)
    monkeypatch.setattr(nightly, "run_shopee_rebuild", window)

    class _Session:
        info: dict[str, Any] = {}

        async def commit(self):
            return None

        async def execute(self, *args, **kwargs):
            return None

    class _Factory:
        def __call__(self):
            return self

        async def __aenter__(self):
            return _Session()

        async def __aexit__(self, *exc):
            return False

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def no_scope(session, shop_id):
        yield

    monkeypatch.setattr(shop_chain, "with_shop_scope", no_scope)
    ctx = shop_chain.new_context(uuid.uuid4(), "shopee", mode=shop_chain.MODE_CATCHUP)
    await shop_chain.run_step("gold", _Factory(), ctx, now=datetime.now(UTC))
    assert calls == ["roles", "rebuild"]
