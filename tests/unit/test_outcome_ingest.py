"""Outcome feedback loop — Issue #94 (P1-3).

AC2 → test_ac2_duplicate_idempotency_key_skips_edge_rewrite
AC3 → test_ac3_calibration_weight_reflects_gmv_delta
"""

import uuid
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.models import Creator, Shop, User
from juli_backend.repositories.repos import GraphRepo
from juli_backend.services.feedback import (
    compute_calibration_weight,
    ingest_campaign_outcome,
)


def _user(uid: uuid.UUID) -> User:
    return User(id=uid, phone=f"+8491{uid.int % 10_000_000:07d}")


def _shop(sid: uuid.UUID, uid: uuid.UUID) -> Shop:
    return Shop(id=sid, user_id=uid, shop_name="Outcome Shop")


def _creator(cid: uuid.UUID, sid: uuid.UUID) -> Creator:
    return Creator(
        id=cid,
        shop_id=sid,
        tiktok_creator_id=f"tt_{cid.hex[:8]}",
        name="Creator Outcome",
    )


def test_ac3_calibration_weight_reflects_gmv_delta():
    """AC3: weight caps at 1 when realized meets or exceeds predicted."""
    assert compute_calibration_weight(
        predicted_gmv=Decimal("1000000"),
        realized_gmv=Decimal("2000000"),
    ) == Decimal("1")
    assert compute_calibration_weight(
        predicted_gmv=Decimal("1000000"),
        realized_gmv=Decimal("500000"),
    ) == Decimal("0.5")


@pytest.mark.asyncio
async def test_ac2_duplicate_idempotency_key_skips_edge_rewrite(
    session: AsyncSession, user_id: uuid.UUID
):
    """AC2: duplicate ingest with same idempotency key does not add edges."""
    shop_id = uuid.uuid4()
    creator_id = uuid.uuid4()
    product_id = uuid.uuid4()
    session.add_all([_user(user_id), _shop(shop_id, user_id), _creator(creator_id, shop_id)])
    await session.flush()

    key = "campaign-outcome-94"
    first = await ingest_campaign_outcome(
        session,
        shop_id,
        idempotency_key=key,
        creator_id=creator_id,
        product_ids=[product_id],
        predicted_gmv=Decimal("10000000"),
        realized_gmv=Decimal("12000000"),
    )
    second = await ingest_campaign_outcome(
        session,
        shop_id,
        idempotency_key=key,
        creator_id=creator_id,
        product_ids=[product_id],
        predicted_gmv=Decimal("10000000"),
        realized_gmv=Decimal("99999999"),
    )

    assert first.is_duplicate is False
    assert first.edge_count == 1
    assert second.is_duplicate is True
    assert second.edge_count == 0
    assert second.campaign_id == first.campaign_id

    repo = GraphRepo(session)
    edges = await repo.list_edges(shop_id, edge_type="predicted_vs_actual")
    assert len(edges) == 1
    assert edges[0].weight == Decimal("1")


# --- naive-UTC regression: POST /v1/outcomes 500 on Postgres -----------------
# campaigns.completed_at and graph_edges.computed_at are naive DateTime columns;
# asyncpg rejects tz-aware values for them. SQLite (the `session` fixture) accepts
# both, which is why only Postgres surfaced it.


@pytest.mark.asyncio
@pytest.mark.parametrize("existing_campaign", [False, True])
async def test_ingest_writes_naive_utc_timestamps(monkeypatch, existing_campaign):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from juli_backend.services.feedback import outcome_ingest as mod

    campaign = SimpleNamespace(
        id=uuid.uuid4(),
        predicted_gmv=Decimal("10"),
        predicted_conversion=None,
        completed_at=None,
    )
    repo = MagicMock()
    repo.find_campaign_by_idempotency = AsyncMock(return_value=None)
    repo.get_campaign = AsyncMock(return_value=campaign)
    repo.create_campaign = AsyncMock(return_value=campaign)
    repo.upsert_edge = AsyncMock()
    monkeypatch.setattr(mod, "GraphRepo", lambda _s: repo)
    session = MagicMock()
    session.flush = AsyncMock()

    await mod.ingest_campaign_outcome(
        session,
        uuid.uuid4(),
        idempotency_key="k",
        creator_id=uuid.uuid4(),
        product_ids=[uuid.uuid4()],
        realized_gmv=Decimal("5"),
        campaign_id=uuid.uuid4() if existing_campaign else None,
    )

    assert campaign.completed_at is not None
    assert campaign.completed_at.tzinfo is None
    computed_at = repo.upsert_edge.await_args.kwargs["computed_at"]
    assert computed_at.tzinfo is None


@pytest.mark.asyncio
@pytest.mark.parametrize("existing_campaign", [False, True])
async def test_ingest_outcome_persists_on_postgres(existing_campaign):
    """Real asyncpg round trip (skips without DATABASE_URL pointing at Postgres)."""
    import os

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from juli_backend.core.config.runtime import async_database_url
    from juli_backend.models.models import Campaign

    url = os.environ.get("DATABASE_URL", "").strip()
    if not url.startswith("postgresql"):
        pytest.skip("DATABASE_URL is not set to a Postgres instance")

    engine = create_async_engine(async_database_url(url))
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as sess:
            uid, sid, cid, pid = (uuid.uuid4() for _ in range(4))
            # No ORM relationships between these rows, so flush parents first.
            sess.add(_user(uid))
            await sess.flush()
            sess.add(_shop(sid, uid))
            await sess.flush()
            sess.add(_creator(cid, sid))
            await sess.flush()
            campaign_id = None
            if existing_campaign:
                repo = GraphRepo(sess)
                campaign_id = (
                    await repo.create_campaign(
                        sid, creator_id=cid, product_ids=[str(pid)], status="active"
                    )
                ).id
                await sess.flush()
            result = await ingest_campaign_outcome(
                sess,
                sid,
                idempotency_key=f"pg-{uuid.uuid4().hex}",
                creator_id=cid,
                product_ids=[pid],
                realized_gmv=Decimal("100"),
                campaign_id=campaign_id,
            )
            await sess.flush()
            assert result.edge_count == 1
            row = await sess.get(Campaign, result.campaign_id)
            assert row.completed_at is not None
            await sess.rollback()
    finally:
        await engine.dispose()
