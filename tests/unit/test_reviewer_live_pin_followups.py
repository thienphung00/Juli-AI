"""batch-1201 slice 4 (owner #49-#54, verifier findings on slice 1): the reviewer's live pins.

- FX1: a pin is ``sample`` only when its shop row is ``kind = 'sample'``.
- FX2 / FX3: nothing a sample-pin request or its queued work does resolves, refreshes or builds a
  TikTok credential or client.
- A13: the account data export for the sample and sandbox reviewers.
- A14: board reset and the imported-cards preview / commit / status on the sample pin.
- A15: every newly opened sandbox-pin write leaves a reviewer audit row.
- A16: one AI draft per product per draft type per reviewer ACCOUNT.
- FX4-FX6: the refused upload, the route table pin, the like-for-like sandbox comparison.

The world, tripwire and published-task fixtures are the slice 1 ones
(``tests/unit/test_reviewer_seller_routes.py``).
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from juli_backend.api import reviewer as reviewer_gate
from juli_backend.models.models import Shop
from juli_backend.services.reviewer.config import shop_alias_id
from tests.support import reviewer as rv
from tests.support.api import client_for
from tests.unit import test_reviewer_seller_routes as base
from tests.unit.test_reviewer_no_write import _snapshot
from tests.unit.test_reviewer_seller_routes import _app, _fill, _served

# The slice 1 fixtures (the autouse ones apply here too).
no_network = base.no_network
uuid_params_on_sqlite = base.uuid_params_on_sqlite
postgres_only_pages = base.postgres_only_pages
reviewer_env = base.reviewer_env
world = base.world
published = base.published
tripwire = base.tripwire

_R = "juli_backend.api.routes."


# -- FX1: a sample pin must be a kind='sample' shop ------------------------------------------------


async def test_a_real_kind_shop_listed_as_sample_is_masked_and_refuses_every_live_route(
    session, world, published, tripwire
):
    await session.execute(update(Shop).where(Shop.id == world.sample_id).values(kind="real"))
    await session.commit()
    rv.reset_caches()
    headers = {
        "Authorization": f"Bearer {rv.token(world.reviewer_id)}",
        "X-Shop-Id": str(shop_alias_id(world.sample_id)),
    }
    live = [r for r in _served() if r.key in reviewer_gate.LIVE_PIN_ENDPOINTS]
    before = await _snapshot(session, reviewer_id=world.reviewer_id)
    async with client_for(_app(session)) as client:
        me = await client.get("/v1/reviewer/me", headers=headers)
        assert me.status_code == 200, me.text
        assert me.json()["mode"] == "masked"
        for route in live:
            response = await client.request(
                route.method,
                _fill(route.path),
                headers=headers,
                json=None if route.method == "GET" else {},
            )
            assert response.status_code == 403, (route.path, response.text)
            assert response.headers["x-juli-reviewer-denied"] == "read_only", route.path
    assert await _snapshot(session, reviewer_id=world.reviewer_id) == before
    assert published == [] and not tripwire.hits
    kind = (await session.execute(select(Shop.kind).where(Shop.id == world.sample_id))).scalar_one()
    assert kind == "real"


# -- FX2: no sample-pin work resolves or refreshes a TikTok credential ----------------------------


@pytest.fixture
def resolver_tripwire(monkeypatch, session, world) -> list[str]:
    """The TikTok poll env is configured, the sandbox token is an hour from expiry, and every
    credential resolver (and the lazy refresh behind them) is recorded instead of run."""
    from juli_backend.core import security
    from juli_backend.core.security import credential_resolver

    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")
    monkeypatch.setenv("TIKTOK_REDIRECT_URI", "https://example.invalid/callback")
    hits: list[str] = []

    def _trip(name: str) -> Any:
        async def _hit(*args: Any, **kwargs: Any) -> Any:
            hits.append(name)
            raise RuntimeError(f"{name} reached")

        return _hit

    for name in ("resolve_sandbox_write_credential", "resolve_read_credential_for_shop"):
        monkeypatch.setattr(security, name, _trip(name))
        monkeypatch.setattr(credential_resolver, name, _trip(name))
    monkeypatch.setattr(credential_resolver, "_lazy_refresh", _trip("_lazy_refresh"))
    return hits


async def _expire_sandbox_token_soon(session, world) -> None:
    from juli_backend.models.models import TikTokCredential
    from tests.support.builders import utc_now_naive

    await session.execute(
        update(TikTokCredential)
        .where(TikTokCredential.shop_id == world.sandbox_id)
        .values(token_expires_at=utc_now_naive() + timedelta(hours=1))
    )
    await session.commit()


def _session_factory(session) -> Any:
    @asynccontextmanager
    async def _open() -> Any:
        yield session

    return lambda: _open


async def test_the_sample_refresh_task_resolves_no_credential_and_ends_cleanly(
    session, world, resolver_tripwire, tripwire, monkeypatch
):
    from juli_backend.integrations.tiktok.reviewer_scope import reviewer_session
    from juli_backend.workers.tasks import action_card_refresh

    await _expire_sandbox_token_soon(session, world)
    monkeypatch.setattr(action_card_refresh, "_ensure_session_factory", _session_factory(session))
    with reviewer_session():
        await action_card_refresh._refresh_async(world.sample_id)  # no NoReadCredentialForShop
    assert resolver_tripwire == [] and not tripwire.hits


async def test_without_the_reviewer_mark_the_same_task_reaches_the_resolver(
    session, world, resolver_tripwire, monkeypatch
):
    """The control: the tripwire sees the path the guard closes."""
    from juli_backend.workers.tasks import action_card_refresh

    monkeypatch.setattr(action_card_refresh, "_ensure_session_factory", _session_factory(session))
    with pytest.raises(RuntimeError):
        await action_card_refresh._refresh_async(world.sample_id)
    assert resolver_tripwire == [
        "resolve_sandbox_write_credential",
        "resolve_read_credential_for_shop",
    ]


@pytest.mark.parametrize(("pin", "reads"), [("sample", False), ("sandbox", True)])
async def test_a_reviewers_content_analysis_reads_tiktok_only_for_the_sandbox_shop(
    session, world, resolver_tripwire, monkeypatch, pin, reads
):
    from juli_backend.integrations.tiktok.reviewer_scope import reviewer_session
    from juli_backend.services.agent import composition
    from juli_backend.services.content_analysis.product_info import TikTokProductReader

    built: list[uuid.UUID] = []

    async def _resources(session: Any, shop_id: uuid.UUID) -> Any:
        built.append(shop_id)
        raise RuntimeError("no client in tests")

    monkeypatch.setattr(composition, "build_read_resources", _resources)
    await _expire_sandbox_token_soon(session, world)
    product = "1740000000000000001" if pin == "sample" else "1730000000000000001"
    with reviewer_session():
        info = await TikTokProductReader().read(session, world.shop_id(pin), product)
    assert info.name  # Juli's own row is still read
    assert built == ([world.shop_id(pin)] if reads else [])
    assert resolver_tripwire == []


# -- FX3: sample "Hoàn tác" never builds a sandbox client -----------------------------------------


async def test_a_sample_revert_of_a_run_with_write_values_builds_no_sandbox_client(
    session, world, published, tripwire, monkeypatch
):
    from juli_backend.api.routes import demo_run_changes
    from juli_backend.integrations.tiktok import SandboxWriteClientFactory
    from juli_backend.models.models import ActionCard, ActionCardApproval, Product, WorkflowRun
    from juli_backend.models.run_changes import RunWriteValue

    sid = world.sample_id
    card = await session.get(ActionCard, world.sample_card_id)
    card.status = "approved"
    product = (
        await session.execute(
            select(Product).where(
                Product.shop_id == sid, Product.tiktok_product_id == "1740000000000000001"
            )
        )
    ).scalar_one()
    session.add(
        ActionCardApproval(
            action_card_id=card.id,
            approved_by_user_id=world.reviewer_id,
            approved_at=rv.naive_now(),
            card_snapshot={},
        )
    )
    run = WorkflowRun(
        id=uuid.uuid4(),
        shop_id=sid,
        product_id=product.id,
        action_card_id=card.id,
        state={},
        status="completed",
        stop_reason="final_response",
        workflow_key="optimize_product_2",
        prompt_version="v1",
        prompt_sha256="0" * 64,
        write_mode="simulated",
    )
    session.add(run)
    await session.flush()
    session.add(
        RunWriteValue(
            shop_id=sid,
            workflow_run_id=run.id,
            tool_call_id="call_w1",
            tool_name="update_product_listing",
            tiktok_product_id=product.tiktok_product_id,
            field="title",
            before_value="A",
            after_value="B",
            after_source="read_back",
        )
    )
    await session.commit()
    run_id = run.id
    built: list[str] = []
    monkeypatch.setattr(
        SandboxWriteClientFactory,
        "create_resources",
        lambda self, config: built.append(config.merchant_auth_id),
    )
    monkeypatch.setattr(demo_run_changes, "_enqueue_run_agent_workflow", lambda run_id: "t")
    async with client_for(_app(session)) as client:
        response = await client.post(
            f"/v1/demo/runs/{run_id}/revert",
            headers=world.headers("sample"),
            json={"reason_code": "metrics_dropped"},
        )
    assert response.status_code == 503, response.text  # "live_read_failed": nothing read
    assert built == [] and published == [] and not tripwire.hits
    reverts = (
        (await session.execute(select(WorkflowRun).where(WorkflowRun.reverts_run_id == run_id)))
        .scalars()
        .all()
    )
    assert reverts == []
