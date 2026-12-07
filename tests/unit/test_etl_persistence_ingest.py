"""MMU-9a — ETL ingest persistence public surface (#558)."""

from __future__ import annotations

import inspect
import uuid
from typing import get_type_hints

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

import juli_backend.database as database_pkg
from juli_backend.database import Base as DatabaseBase
from juli_backend.database import get_session, init_session_factory
from juli_backend.models.models import ProcessedEvent as LegacyProcessedEvent
from juli_backend.models.models import Shop, User
from juli_backend.orm_base import Base as SharedBase
from juli_backend.repositories.repos import (
    ProcessedEventsRepo as LegacyProcessedEventsRepo,
)
from juli_backend.services.etl import consumer as etl_consumer
from juli_backend.services.etl.persistence.ingest import (
    ProcessedEvent,
    ProcessedEventsRepo,
)
from juli_backend.services.etl.persistence.ingest import model as ingest_model
from juli_backend.services.etl.persistence.ingest import repo as ingest_repo


def test_at_least_one_domain_moved_end_to_end_imports_updated() -> None:
    """AC2 — ETL ingest domain owns ProcessedEvent/Repo with updated import paths."""
    assert ProcessedEvent.__tablename__ == "processed_events"
    assert ProcessedEvent is LegacyProcessedEvent
    assert ProcessedEventsRepo is LegacyProcessedEventsRepo
    assert ProcessedEvent.__module__ == "juli_backend.services.etl.persistence.ingest.model"
    assert ProcessedEventsRepo.__module__ == "juli_backend.services.etl.persistence.ingest.repo"

    consumer_source = inspect.getsource(etl_consumer)
    assert (
        "from juli_backend.services.etl.persistence.ingest import ProcessedEventsRepo"
        in consumer_source
    )

    assert (
        database_pkg._LAZY_EXPORTS["ProcessedEvent"]
        == "juli_backend.services.etl.persistence.ingest"
    )
    assert (
        database_pkg._LAZY_EXPORTS["ProcessedEventsRepo"]
        == "juli_backend.services.etl.persistence.ingest"
    )


def test_shared_session_base_remain_in_database_shared_infra() -> None:
    """AC3 — moved ingest persistence still uses Database shared Base/session primitives."""
    assert DatabaseBase is SharedBase
    assert issubclass(ProcessedEvent, SharedBase)
    assert ProcessedEvent.__table__.metadata is SharedBase.metadata

    session_hint = get_type_hints(ProcessedEventsRepo.__init__)["session"]
    assert session_hint is AsyncSession

    assert callable(get_session)
    assert callable(init_session_factory)


@pytest.mark.asyncio
async def test_processed_events_repo_claim_idempotency_contract(session, user_id) -> None:
    user = User(id=user_id, phone="+84901111111")
    shop = Shop(
        id=uuid.uuid4(),
        user_id=user_id,
        shop_name="Ingest Shop",
        tiktok_shop_id="7000000000999",
    )
    session.add_all([user, shop])
    await session.flush()

    repo = ProcessedEventsRepo(session)
    event_id = "evt-mmu9a-1"

    assert await repo.claim(event_id=event_id, shop_id=shop.id) is True
    assert await repo.claim(event_id=event_id, shop_id=shop.id) is False


def test_no_polyglot_db_single_deployable_shared_postgres() -> None:
    """AC4 — moved ingest persistence stays on shared Base + AsyncSession only."""
    assert issubclass(ProcessedEvent, SharedBase)
    assert ProcessedEvent.__table__.metadata is SharedBase.metadata

    session_hint = get_type_hints(ProcessedEventsRepo.__init__)["session"]
    assert session_hint is AsyncSession

    combined_source = inspect.getsource(ingest_model) + inspect.getsource(ingest_repo)
    forbidden_wiring = (
        "create_engine",
        "create_async_engine",
        "redis",
        "MongoClient",
        "boto3",
        "DATABASE_URL",
    )
    for token in forbidden_wiring:
        assert token not in combined_source, f"unexpected alternate datastore wiring: {token}"
