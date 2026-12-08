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


# -- FX5: every route open to a reviewer, with its read / write label, pinned ---------------------

#: ``api/reviewer.LIVE_PIN_ROUTES`` as reviewed: a new route, a removed one or a changed label fails
#: here (a write labelled "read" would lose its reviewer audit row unnoticed).
LIVE_PIN_LABELS: dict[str, str] = {
    "GET action_cards:get_action_card_inputs": "read",
    "GET action_cards:list_action_cards": "read",
    "POST action_cards:refresh_action_cards": "write",
    "GET connector_fill_flag:demo_connector_fill": "read",
    "GET creators:get_creator_content": "read",
    "GET creators:list_creators": "read",
    "POST demo_content_analysis:create_content_upload": "write",
    "PUT demo_content_analysis:upload_content_chunk": "write",
    "POST demo_content_runs:mark_content_published": "write",
    "POST demo_content_runs:redraft_content_script": "write",
    "POST demo_content_runs:use_content_script": "write",
    "POST demo_execution:reject_demo_decision": "write",
    "POST demo_planned_changes:apply": "write",
    "GET demo_planned_changes:download_template": "read",
    "GET demo_planned_changes:get_overview": "read",
    "GET demo_planned_changes:get_version": "read",
    "GET demo_planned_changes:list_versions": "read",
    "POST demo_planned_changes:preview": "read",
    "POST demo_run_changes:dismiss_revert_question": "write",
    "POST demo_run_flows:mark_run_applied": "write",
    "POST demo_shop_inputs:apply_shop_inputs": "write",
    "GET demo_shop_inputs:download_template": "read",
    "GET demo_shop_inputs:get_shop_inputs": "read",
    "GET demo_shop_inputs:get_versions": "read",
    "POST demo_shop_inputs:preview_shop_inputs": "read",
    "POST demo_shop_inputs:restore_shop_input": "write",
    "GET demo_shopee_analytics:shopee_export_ke_hoach": "read",
    "GET demo_shopee_analytics:shopee_export_tong_quan": "read",
    "GET demo_shopee_analytics:shopee_kols_compare": "read",
    "POST demo_shopee_board:commit_external": "write",
    "GET demo_shopee_board:external_import_status": "read",
    "POST demo_shopee_board:preview_external": "read",
    "POST demo_shopee_board:reset_board": "write",
    "PUT demo_shopee_builder:add_exclusion": "write",
    "GET demo_shopee_builder:builder_banner": "read",
    "POST demo_shopee_builder:builder_banner_save": "write",
    "GET demo_shopee_builder:builder_campaigns": "read",
    "POST demo_shopee_builder:builder_choose": "write",
    "GET demo_shopee_builder:builder_co_purchase": "read",
    "GET demo_shopee_builder:builder_cost_rows": "read",
    "POST demo_shopee_builder:builder_cost_preview": "read",
    "PUT demo_shopee_builder:builder_cost_save": "write",
    "DELETE demo_shopee_builder:builder_cost_clear": "write",
    "POST demo_shopee_builder:builder_compare": "read",
    "POST demo_shopee_builder:builder_cover_drafts": "write",
    "POST demo_shopee_builder:builder_description_drafts": "write",
    "POST demo_shopee_builder:builder_evaluate": "read",
    "POST demo_shopee_builder:builder_group": "write",
    "GET demo_shopee_builder:builder_keywords": "read",
    "GET demo_shopee_builder:builder_products": "read",
    "POST demo_shopee_builder:builder_title_drafts": "write",
    "GET demo_shopee_builder:builder_variations": "read",
    "GET demo_shopee_builder:list_exclusions": "read",
    "DELETE demo_shopee_builder:undo_exclusion": "write",
    "POST demo_shopee_builder_p98:ads_setup": "read",
    "POST demo_shopee_builder_p98:combo_options": "read",
    "POST demo_shopee_builder_p98:kol_setup": "read",
    "GET demo_shopee_market:builder_market_range": "read",
    "GET demo_shopee_market:product_market_price": "read",
    "GET demo_shopee_pages:seller_ads": "read",
    "GET demo_shopee_pages:seller_flows": "read",
    "GET demo_shopee_pages:seller_keywords": "write",
    "GET demo_shopee_pages:seller_orders": "read",
    "GET demo_shopee_pages:seller_products": "read",
    "GET demo_shopee_pages:seller_promotions": "read",
    "GET demo_shopee_reco_execution:get_execution": "read",
    "GET demo_shopee_reco_execution:get_measurements": "read",
    "POST demo_shopee_reco_manual:compare_variants": "read",
    "POST demo_shopee_reco_manual:create_manual_card": "write",
    "POST demo_shopee_reco_plan:add_card": "write",
    "POST demo_shopee_reco_plan:change_set_window": "write",
    "POST demo_shopee_reco_plan:confirm_plan": "write",
    "POST demo_shopee_reco_plan:create_group": "write",
    "GET demo_shopee_reco_plan:export_plan": "read",
    "GET demo_shopee_reco_plan:get_plan_stock": "read",
    "GET demo_shopee_reco_plan:get_aggregate": "read",
    "GET demo_shopee_reco_plan:get_plan": "read",
    "GET demo_shopee_reco_plan:get_plan_by_id": "read",
    "POST demo_shopee_reco_plan:group_cancel": "write",
    "POST demo_shopee_reco_plan:group_period": "write",
    "POST demo_shopee_reco_plan:group_remove_member": "write",
    "GET demo_shopee_reco_plan:list_change_sets": "read",
    "GET demo_shopee_reco_plan:list_plans": "read",
    "POST demo_shopee_reco_plan:move_card": "write",
    "GET demo_shopee_reco_plan:plan_by_code": "read",
    "POST demo_shopee_reco_plan:plan_whatif": "write",
    "POST demo_shopee_reco_plan:plan_window": "write",
    "POST demo_shopee_reco_plan:refresh_base": "write",
    "POST demo_shopee_reco_plan:remove_card": "write",
    "POST demo_shopee_reco_plan:switch_version": "write",
    "POST demo_shopee_recommendations:approve_recommendation": "write",
    "POST demo_shopee_recommendations:dismiss_recommendation": "write",
    "GET demo_shopee_recommendations:list_recommendations": "read",
    "GET demo_shopee_recommendations:recommendation_detail": "read",
    "POST demo_shopee_recommendations:recommendation_executed": "write",
    "POST demo_shopee_recommendations:recommendation_reverted": "write",
    "POST demo_shopee_recommendations:recommendation_whatif": "write",
    "POST demo_shopee_recommendations:request_change": "write",
    "PUT demo_stock_alert:set_tracking": "write",
    "GET demo_stock_alert:stock_list": "read",
    "POST executions:enqueue_execution": "write",
    "GET executions:get_execution_status": "read",
    "POST ingest_fill:seller_cancel_fill_job": "write",
    "GET ingest_fill:seller_fill_jobs": "write",
    "POST orders:confirm_shipment": "write",
    "GET orders:list_orders": "read",
    "POST outcomes:record_outcome": "write",
    "GET products:list_products": "read",
    "GET recommendations:list_recommendations": "write",
    "GET tiktok_sync_status:get_current_shop_sync_status": "read",
    "GET workflow_outcomes:get_workflow_outcome_metrics": "read",
}


def test_the_live_pin_table_and_its_labels_are_pinned():
    got = {
        f"{method} {endpoint.removeprefix(_R)}": kind
        for (method, endpoint), (kind, _) in reviewer_gate.LIVE_PIN_ROUTES.items()
    }
    assert got == LIVE_PIN_LABELS
    # every write is audited on the sample pin, and (A15) on the sandbox pin
    assert reviewer_gate.LIVE_PIN_WRITE_ENDPOINTS <= reviewer_gate.SAMPLE_AUDITED_ENDPOINTS
    assert {f"{m} {e.removeprefix(_R)}" for m, e in reviewer_gate.LIVE_PIN_WRITE_ENDPOINTS} == {
        key for key, kind in LIVE_PIN_LABELS.items() if kind == "write"
    }


#: The POST routes labelled "read" (each computes and stores nothing).
_POST_READS = {
    "demo_shop_inputs:preview_shop_inputs",
    "demo_planned_changes:preview",
    "demo_shopee_board:preview_external",
    "demo_shopee_reco_manual:compare_variants",
    "demo_shopee_builder:builder_evaluate",
    "demo_shopee_builder:builder_compare",
    "demo_shopee_builder:builder_cost_preview",
    "demo_shopee_builder_p98:ads_setup",
    "demo_shopee_builder_p98:combo_options",
    "demo_shopee_builder_p98:kol_setup",
}


async def _xlsx_of(client: Any, url: str, headers: dict[str, str]) -> dict[str, str]:
    import base64

    template = await client.get(url, headers=headers)
    assert template.status_code == 200, (url, template.text[:200])
    return {"file_b64": base64.b64encode(template.content).decode()}


async def test_every_route_labelled_read_writes_nothing_on_the_sample_pin(
    session, world, published, tripwire
):
    """GET and POST alike, with bodies that validate: a "read" that stores a row fails here (the
    GET-only sweep of slice 1 could not see a POST labelled read)."""
    import base64

    from tests.unit.test_reviewer_sample_shopee import _body
    from tests.unit.test_shopee_reco_board_sync import _xlsx

    reads = [
        r
        for r in _served()
        if r.key in reviewer_gate.LIVE_PIN_ENDPOINTS
        and r.key not in reviewer_gate.LIVE_PIN_WRITE_ENDPOINTS
    ]
    posts = [r for r in reads if r.method != "GET"]
    assert {r.endpoint.removeprefix(_R) for r in posts} == _POST_READS
    headers = world.headers("sample")
    before = await _snapshot(session, reviewer_id=world.reviewer_id)
    async with client_for(_app(session)) as client:
        files = {
            "demo_shop_inputs:preview_shop_inputs": await _xlsx_of(
                client, "/v1/demo/shop-inputs/template", headers
            ),
            "demo_planned_changes:preview": await _xlsx_of(
                client, "/v1/demo/shop-inputs/planned-changes/template", headers
            ),
            "demo_shopee_board:preview_external": {"file_b64": base64.b64encode(_xlsx()).decode()},
        }
        for route in reads:
            name = route.endpoint.removeprefix(_R)
            body = files.get(name) or _body(route.method, route.path)
            response = await client.request(
                route.method, _fill(route.path), headers=headers, json=body
            )
            assert response.status_code != 500, (route.path, response.text)
            if route.method != "GET":
                # no KOL in this fixture: the KOL setup answers its own 404 (as for a seller)
                expected = 404 if route.path.endswith("/kol/setup") else 200
                assert response.status_code == expected, (route.path, response.text[:300])
            assert await _snapshot(session, reviewer_id=world.reviewer_id) == before, route.path
    assert published == [] and not tripwire.hits


# -- FX6 / A18: the sandbox pin like for like, with real records and valid bodies -----------------

#: The differences between the sandbox shop's seller and the sandbox reviewer the owner keeps
#: (#56, batch-1201 s4), each by name. Anything else that differs fails the test.
NAMED_SANDBOX_DIFFERENCES: dict[str, str] = {
    "GET /v1/demo/runs": "P66: the reviewer lists its own runs and the shop's since its account",
    "POST /v1/demo/runs/{run}/revert": "P70: Hoàn tác only for a run the reviewer started (404)",
    "GET /v1/demo/decisions": "P64: the sandbox reviewer also sees the create-product cards",
}


async def test_the_sandbox_reviewer_answers_like_its_seller_but_for_the_named_differences(
    session, world, published, monkeypatch
):
    from juli_backend.api.routes import demo_run_changes
    from juli_backend.models.models import ActionCard, ActionCardApproval, Product, WorkflowRun
    from juli_backend.models.run_changes import RunWriteValue

    sid = world.sandbox_id
    product = (await session.execute(select(Product).where(Product.shop_id == sid))).scalar_one()
    cards = []
    for n, (key, state) in enumerate(
        (("optimize_product_1", "active"), ("optimize_product_3", "consumed")), 1
    ):
        card = ActionCard(
            id=uuid.uuid4(),
            shop_id=sid,
            workflow_key=key,
            subject_type="product",
            subject_id=str(product.id),
            priority=n,
            severity="medium",
            title=f"Thẻ {n}",
            description="Thẻ",
            recommendation_payload=rv.card_payload(),
            status=state,
            surfaced_at=rv.naive_now(),
            computed_at=rv.naive_now(),
            revision=n,
        )
        cards.append(card)
        session.add(card)
    run = WorkflowRun(
        id=uuid.uuid4(),
        shop_id=sid,
        product_id=product.id,
        state={},
        status="completed",
        workflow_key="optimize_product_2",
        prompt_version="v1",
        prompt_sha256="0" * 64,
        action_card_id=cards[1].id,
    )
    session.add(run)
    session.add(
        ActionCardApproval(
            id=uuid.uuid4(),
            action_card_id=cards[1].id,
            approved_by_user_id=world.sandbox_owner_id,
            approved_at=rv.naive_now(),
            card_snapshot={},
        )
    )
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
    run_id, card_id = run.id, cards[0].id
    band = {"scope_ref": "ctr", "value": 12.5, "set_by": "seller"}
    calls: list[tuple[str, str, str, Any]] = [
        ("GET", "/v1/shops/me", "/v1/shops/me", None),
        ("GET", "/v1/shops/me/permissions", "/v1/shops/me/permissions", None),
        ("GET", "/v1/shops/me/onboarding", "/v1/shops/me/onboarding", None),
        ("GET", "/v1/shops/me/term", "/v1/shops/me/term", None),
        ("GET", "/v1/products", "/v1/products", None),
        ("GET", "/v1/orders", "/v1/orders", None),
        ("GET", "/v1/action-cards", "/v1/action-cards", None),
        ("GET", "/v1/demo/decisions", "/v1/demo/decisions", None),
        ("GET", f"/v1/demo/decisions/{card_id}", "/v1/demo/decisions/{card}", None),
        ("GET", "/v1/demo/runs", "/v1/demo/runs", None),
        ("GET", f"/v1/demo/runs/{run_id}", "/v1/demo/runs/{run}", None),
        ("GET", f"/v1/demo/runs/{run_id}/changes", "/v1/demo/runs/{run}/changes", None),
        ("GET", "/v1/demo/rules", "/v1/demo/rules", None),
        ("GET", "/v1/demo/shop-inputs", "/v1/demo/shop-inputs", None),
        ("GET", "/v1/demo/content-analysis", "/v1/demo/content-analysis", None),
        ("GET", "/v1/shops/me/sync-status", "/v1/shops/me/sync-status", None),
        ("GET", "/v1/demo/juli/enabled", "/v1/demo/juli/enabled", None),
        ("PUT", "/v1/demo/rules/stability_band", "/v1/demo/rules/stability_band", band),
        (
            "DELETE",
            "/v1/demo/rules/stability_band?scope_ref=ctr",
            "/v1/demo/rules/stability_band",
            None,
        ),
        (
            "POST",
            f"/v1/demo/runs/{run_id}/revert",
            "/v1/demo/runs/{run}/revert",
            {"reason_code": "metrics_dropped"},
        ),
    ]

    async def _read(_session: Any, _shop_id: Any, product_id: str, write_mode: Any = None) -> Any:
        return {"id": product_id, "title": "B"}

    app = _app(session)
    app.dependency_overrides[demo_run_changes.get_live_product_reader] = lambda: _read
    monkeypatch.setattr(demo_run_changes, "_enqueue_run_agent_workflow", lambda run_id: "t")
    owner = {
        "Authorization": f"Bearer {rv.token(world.sandbox_owner_id, platform=None)}",
        "X-Shop-Id": str(sid),
    }
    reviewer = world.headers("sandbox")
    differing: set[str] = set()
    async with client_for(app) as client:
        for method, url, name, body in calls:
            # the reviewer goes first on the revert, so a seller's revert cannot mask it
            order = (reviewer, owner) if name.endswith("/revert") else (owner, reviewer)
            answers = {}
            for headers in order:
                if method == "DELETE":
                    await client.put("/v1/demo/rules/stability_band", json=band, headers=headers)
                kwargs = {"json": body} if body is not None else {}
                response = await client.request(method, url, headers=headers, **kwargs)
                answers["reviewer" if headers is reviewer else "owner"] = response
            seller, mine = answers["owner"], answers["reviewer"]
            assert "x-juli-reviewer-denied" not in mine.headers, (url, mine.text)
            same = seller.status_code == mine.status_code and (
                method != "GET" or seller.content == mine.content
            )
            if not same:
                differing.add(f"{method} {name}")
    assert differing == set(NAMED_SANDBOX_DIFFERENCES), differing


# -- X4 (verifier F6): every live-pin write, the sandbox's seller against the sandbox reviewer ---

#: Live-pin writes where the sandbox reviewer may answer differently from the shop's seller, each
#: by name (owner #56). None today: every one of the writes answers alike.
NAMED_SANDBOX_WRITE_DIFFERENCES: dict[str, str] = {}

_CONTENT_SCRIPT = {
    "scenes": [{"visual": "a", "t_from": 0, "t_to": 3, "voiceover": "b"}],
    "hook_options": ["h"],
    "cta": "c",
    "hashtags": [],
}


@asynccontextmanager
async def _second_database():
    """An independent in-memory database, built like ``tests/unit/conftest.py``'s."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from juli_backend.database.database import Base

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"ops": None, "bronze": None, "gold": None, "silver": None}
        },
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            yield session
            await session.rollback()
    finally:
        await engine.dispose()


async def _seed_sandbox_records(session: Any, world: Any) -> dict[str, str]:
    """Real records on the sandbox shop for the writes to act on: a card, content runs waiting
    on the seller (choice, choice, publish), a finished run, a creator."""
    from juli_backend.models.models import ActionCard, Creator, Product, WorkflowRun

    sid = world.sandbox_id
    product = (await session.execute(select(Product).where(Product.shop_id == sid))).scalar_one()
    card = ActionCard(
        id=uuid.uuid4(),
        shop_id=sid,
        workflow_key="optimize_product_1",
        subject_type="product",
        subject_id=str(product.id),
        priority=1,
        severity="medium",
        title="Thẻ",
        description="Thẻ",
        recommendation_payload=rv.card_payload(),
        status="active",
        surfaced_at=rv.naive_now(),
        computed_at=rv.naive_now(),
        revision=1,
    )
    session.add(card)
    runs: dict[str, uuid.UUID] = {}
    for name, key, waiting, status in (
        ("use", "content_video", "content_choice", "waiting_external"),
        ("redraft", "content_live", "content_choice", "waiting_external"),
        ("published", "content_video_x", "content_publish", "waiting_external"),
        ("applied", "optimize_product_2", None, "completed"),
    ):
        state: dict[str, Any] = {}
        if key.startswith("content_"):
            state = {
                "content_run": {
                    "kind": "video",
                    "stage": "choice",
                    "requested_version": 1,
                    "drafts": [{"version": 1, "script": _CONTENT_SCRIPT}],
                    "label": "x",
                    "title": "t",
                    "step_at": {},
                    "reads": {},
                    "readings": {},
                    "detect_rounds": 0,
                }
            }
        run = WorkflowRun(
            id=uuid.uuid4(),
            shop_id=sid,
            product_id=product.id,
            state=state,
            status=status,
            workflow_key=key,
            prompt_version="v1",
            prompt_sha256="0" * 64,
            external_wait_reason=waiting,
        )
        session.add(run)
        runs[name] = run.id
    creator = Creator(id=uuid.uuid4(), shop_id=sid, tiktok_creator_id="creator-1", name="c")
    session.add(creator)
    await session.commit()
    return {
        "card": str(card.id),
        "product": str(product.id),
        "creator": str(creator.id),
        **{f"run_{k}": str(v) for k, v in runs.items()},
    }


def _write_call(name: str, path: str, ids: dict[str, str]) -> tuple[str, dict[str, Any] | None]:
    """The URL and a body that validates, for one live-pin write."""
    run = {
        "demo_content_runs:use_content_script": ids["run_use"],
        "demo_content_runs:redraft_content_script": ids["run_redraft"],
        "demo_content_runs:mark_content_published": ids["run_published"],
        "demo_run_flows:mark_run_applied": ids["run_applied"],
    }.get(name, str(uuid.uuid4()))
    url = _fill(path, {"action_card_id": ids["card"], "run_id": run, "order_id": "123"})
    bodies: dict[str, dict[str, Any]] = {
        "outcomes:record_outcome": {
            "idempotency_key": "k-1",
            "creator_id": ids["creator"],
            "product_ids": [ids["product"]],
            "realized_gmv": "1000",
        },
        "executions:enqueue_execution": {
            "approval_id": "a-1",
            "tool_name": "noop.ping",
            "payload": {},
        },
        "demo_execution:reject_demo_decision": {"reason_code": "editing_myself"},
        "demo_content_runs:use_content_script": {"version": 1},
        "demo_shop_inputs:restore_shop_input": {"scope_ref": "x", "version": 1},
        "demo_stock_alert:set_tracking": {"tracked": True},
        "demo_shopee_reco_plan:add_card": {"card_id": ids["card"]},
        "demo_shopee_reco_plan:move_card": {"position": 1},
        "demo_shopee_reco_plan:switch_version": {"version": 1},
        "demo_shopee_reco_plan:create_group": {"members": []},
        "demo_shopee_reco_plan:group_remove_member": {"card_id": ids["card"], "version": 1},
        "demo_shopee_reco_plan:change_set_window": {"days": 7},
        "demo_shopee_recommendations:approve_recommendation": {
            "chosen_version": 1,
            "acknowledge_breaches": True,
        },
        "demo_shopee_recommendations:request_change": {"note": "x"},
        "demo_shopee_reco_manual:create_manual_card": {"variants": []},
        "demo_shopee_builder:builder_choose": {"versions": []},
        "demo_shopee_builder:builder_group": {"versions": [], "members": []},
        "demo_shopee_builder:builder_title_drafts": {"item_id": "1001", "count": 3},
        "demo_shopee_builder:builder_cover_drafts": {"item_id": "1001"},
        "demo_shopee_builder:builder_description_drafts": {"item_id": "1001"},
        "demo_shopee_builder:builder_banner_save": {"item_id": "1001", "spec": {}},
        "demo_shopee_builder:builder_cost_save": {"variation_ids": None, "unit_cost": "1000"},
        "demo_shopee_builder:add_exclusion": {"reason": "khac"},
        "demo_shopee_board:reset_board": {"confirm": True},
    }
    return url, bodies.get(name, {})


async def _template_of(client: Any, url: str, headers: dict[str, str]) -> dict[str, str]:
    """The shop's own template as the file (a Shopee-only template answers 409 here: then any
    file, the apply answers the same 409)."""
    import base64

    template = await client.get(url, headers=headers)
    content = template.content if template.status_code == 200 else b"x"
    return {"file_b64": base64.b64encode(content).decode()}


async def _drive_writes(
    session: Any, world: Any, headers: dict[str, str], ids: dict[str, str]
) -> dict[str, tuple[int, str | None]]:
    """Every live-pin write once, in the served order: (status, reviewer refusal header)."""
    import base64

    from tests.unit.test_reviewer_seller_routes import VIDEO, _upload_body
    from tests.unit.test_shopee_reco_board_sync import _xlsx

    out: dict[str, tuple[int, str | None]] = {}
    writes = [r for r in _served() if r.key in reviewer_gate.LIVE_PIN_WRITE_ENDPOINTS]
    async with client_for(_app(session)) as client:
        files = {
            "demo_shop_inputs:apply_shop_inputs": await _template_of(
                client, "/v1/demo/shop-inputs/template", headers
            ),
            "demo_planned_changes:apply": await _template_of(
                client, "/v1/demo/shop-inputs/planned-changes/template", headers
            ),
            "demo_shopee_board:commit_external": {
                "file_b64": base64.b64encode(_xlsx()).decode(),
                "token": "t",
            },
        }
        opened: Any = None
        for route in writes:
            name = route.endpoint.removeprefix(_R)
            if name == "demo_content_analysis:create_content_upload":
                response = await client.post(
                    route.path, json=_upload_body(base.SANDBOX_PRODUCT), headers=headers
                )
                opened = response
            elif name == "demo_content_analysis:upload_content_chunk":
                upload = opened.json()["data"]["upload"]
                response = await client.put(
                    f"{upload['url']}?offset=0",
                    content=VIDEO,
                    headers={**headers, "X-Upload-Token": upload["token"]},
                )
            else:
                url, body = _write_call(name, route.path, ids)
                if name in files:
                    body = {**files[name], **({"reason": "x"} if "apply" in name else {})}
                response = await client.request(
                    route.method,
                    url,
                    headers=headers,
                    json=None if route.method in ("GET", "DELETE") else body,
                )
            out[name] = (response.status_code, response.headers.get("x-juli-reviewer-denied"))
            await session.rollback()  # the end of the request: whatever it did not commit
    return out


async def test_every_live_pin_write_answers_the_sandbox_reviewer_like_its_seller(
    session, world, published, monkeypatch, tmp_path
):
    """F6 / X4: the 52 live-pin writes, each with a real record and a body that validates, as
    the sandbox shop's seller (one database) and as the sandbox reviewer (an identical second
    one): the same status everywhere but for :data:`NAMED_SANDBOX_WRITE_DIFFERENCES`."""
    from juli_backend.api.routes import demo_content_analysis, demo_execution, demo_run_flows
    from juli_backend.services.action_cards.refresh_cooldown import (
        InMemoryRefreshCooldownGate,
        set_refresh_cooldown_gate,
    )
    from juli_backend.services.reviewer import sandbox as reviewer_sandbox

    monkeypatch.setenv("CONTENT_ANALYSIS_UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("CONTENT_ANALYSIS_MAX_IN_FLIGHT", "20")
    monkeypatch.setattr(demo_content_analysis, "_enqueue", lambda analysis_id, shop_id: "t")
    monkeypatch.setattr(demo_run_flows, "_enqueue_resume_lever_flow", lambda run_id: "t")
    monkeypatch.setattr(demo_execution, "_enqueue_run_agent_workflow", lambda run_id: "t")
    monkeypatch.setattr(demo_execution, "_enqueue_approval_baseline", lambda *a: None)

    owner = {
        "Authorization": f"Bearer {rv.token(world.sandbox_owner_id, platform=None)}",
        "X-Shop-Id": str(world.sandbox_id),
    }
    seller = await _drive_writes(session, world, owner, await _seed_sandbox_records(session, world))

    async with _second_database() as second:
        twin = await base.build_world(second, monkeypatch)
        set_refresh_cooldown_gate(InMemoryRefreshCooldownGate(cooldown_seconds=60))
        reviewer_sandbox.forget_sync_slots()
        mine = await _drive_writes(
            second, twin, twin.headers("sandbox"), await _seed_sandbox_records(second, twin)
        )

    names = {f"{m} {e.removeprefix(_R)}" for m, e in reviewer_gate.LIVE_PIN_WRITE_ENDPOINTS}
    assert {f"{r.method} {r.endpoint.removeprefix(_R)}" for r in _served()} >= names
    assert set(seller) == set(mine) == {n.split(" ", 1)[1] for n in names}
    assert len(seller) == 52
    refused = {n: v for n, (_, v) in mine.items() if v is not None}
    differing = {n for n in seller if seller[n][0] != mine[n][0]}
    assert differing | set(refused) <= set(NAMED_SANDBOX_WRITE_DIFFERENCES), {
        n: (seller[n], mine[n]) for n in differing | set(refused)
    }
    # the bodies are real: the writes the sandbox (a TikTok shop) serves do their work
    done = {n for n, (code, _) in seller.items() if 200 <= code < 300}
    assert {
        "action_cards:refresh_action_cards",
        "recommendations:list_recommendations",
        "executions:enqueue_execution",
        "demo_execution:reject_demo_decision",
        "demo_content_runs:use_content_script",
        "demo_content_runs:redraft_content_script",
        "demo_content_runs:mark_content_published",
        "demo_content_analysis:create_content_upload",
        "demo_content_analysis:upload_content_chunk",
    } <= done, seller
