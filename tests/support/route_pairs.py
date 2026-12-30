"""ETL-R6 route-pair harness helpers (D458, D819): seller and Ops clients on one sample shop.

Each R6 track keeps its own ``tests/unit/test_r6_pairs_<track>.py`` and imports these, so
no two tracks edit one test file. ``tests/unit/test_r6_route_pairs.py`` shows the four checks
(one handler, parity, each scope's 403, unchanged OpenAPI path list). Synthetic data only.
"""

from __future__ import annotations

import functools
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from juli_backend.api.app import create_app
from juli_backend.api.dependencies import get_active_shop
from juli_backend.api.routes.ops import get_ops_user
from juli_backend.core.security import get_current_user
from juli_backend.database import get_session
from juli_backend.models.models import Shop, User
from juli_backend.models.ops import OpsStaff
from juli_backend.services import shop_rules
from juli_backend.services.sample_shop import loader
from scripts.sample_shop.generator import generate
from tests.support.api import client_for
from tests.support.builders import make_user, make_workflow_run

#: The tip's OpenAPI ``METHOD path`` list, taken before the first merge (c03fbe886).
OPENAPI_TIP = Path(__file__).resolve().parents[1] / "fixtures/r6_routes/openapi_paths_tip.json"
SAMPLE_END = date(2026, 11, 10)
SAMPLE_NOW = datetime(2026, 11, 11, 3, 0)
#: Days of synthetic history. The paired payloads (rules, runs) do not read order history, and
#: the full 30 days cost ~10 s a test under load (verifier round 1: a 30 s timeout hit).
SAMPLE_DAYS = 3
_METHODS = {"get", "put", "post", "patch", "delete", "head", "options"}


def openapi_paths(app: FastAPI) -> list[str]:
    """Every ``METHOD path`` of the app's OpenAPI document, sorted."""
    return sorted(
        f"{m.upper()} {p}"
        for p, ops in app.openapi()["paths"].items()
        for m in ops
        if m in _METHODS
    )


def endpoints(app: FastAPI) -> dict[tuple[str, str], Any]:
    """``(method, path) -> endpoint`` of every API route, included routers resolved."""
    try:  # FastAPI with lazy ``include_router`` (see test_route_auth_invariant.py)
        from fastapi.routing import iter_route_contexts

        candidates: Any = iter_route_contexts(app.routes)
    except ImportError:  # pragma: no cover - an eagerly flattening FastAPI
        candidates = app.routes
    out: dict[tuple[str, str], Any] = {}
    for route in candidates:
        if not (hasattr(route, "path") and hasattr(route, "methods")):
            continue
        endpoint = getattr(route, "endpoint", None) or getattr(
            getattr(route, "original_route", None), "endpoint", None
        )
        for method in route.methods or ():
            out[(method, route.path)] = endpoint
    return out


def fill(path: str, **values: Any) -> str:
    for name, value in values.items():
        path = path.replace("{" + name + "}", str(value))
    assert "{" not in path, path
    return path


async def sample_shop(engine: Any, session: AsyncSession) -> tuple[User, Shop]:
    """The synthetic sample shop, loaded as the CLI loads it, plus one rule and one run."""
    report = await loader.load(
        async_sessionmaker(engine, expire_on_commit=False),
        generate(SAMPLE_END, days=SAMPLE_DAYS),
        now=SAMPLE_NOW,
    )
    shop = await session.get(Shop, report.shop_id)
    assert shop is not None
    owner = await session.get(User, shop.user_id)
    assert owner is not None
    await shop_rules.set_rule(
        session,
        shop.id,
        rule_key="max_open_cards",
        scope_ref=None,
        value=7,
        set_by="seller",
        set_by_user_id=owner.id,
    )
    await make_workflow_run(session, shop, status="completed")
    await session.commit()
    return owner, shop


async def staff_user(session: AsyncSession, role: str) -> User:
    """A signed-in Ops staff member with ``role`` (``viewer`` / ``operator`` / ``admin``)."""
    email = f"{role}-{uuid.uuid4().hex[:6]}@app-juli.com"
    user = await make_user(session, email=email)
    session.add(OpsStaff(id=uuid.uuid4(), email=email, role=role, active=True))
    await session.commit()
    return user


@functools.cache
def shared_app() -> FastAPI:
    """One real app per test process: ``create_app`` costs ~2 s, and a pair test needs several
    clients. Each client sets its own dependency overrides and clears them on exit."""
    return create_app()


@asynccontextmanager
async def _client(session: AsyncSession, overrides: dict[Any, Any]) -> AsyncIterator[Any]:
    app = shared_app()

    async def test_session() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides.clear()
    app.dependency_overrides.update({get_session: test_session, **overrides})
    try:
        async with client_for(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def as_seller(session: AsyncSession, user: User, shop: Shop | None = None) -> Any:
    """A seller client. Without ``shop`` the real ``get_active_shop`` runs (``X-Shop-Id``)."""
    overrides: dict[Any, Any] = {get_current_user: lambda: user}
    if shop is not None:
        overrides[get_active_shop] = lambda: shop
    return _client(session, overrides)


def as_staff(session: AsyncSession, user: User) -> Any:
    """An Ops client signed in as ``user`` (Access bypassed by the test's env)."""

    async def current() -> User:
        await session.refresh(user)
        return user

    return _client(session, {get_current_user: current, get_ops_user: current})
