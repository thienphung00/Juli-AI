"""batch-1201 slice 4, owner rows #49-#58: what a reviewer on a live pin may now do, and its limits.

- A13: ``GET /v1/me/export`` -- own account + the selected live pin's shop; masked / no pin refused.
- A14: board reset and the imported-cards preview / commit / status on the sample pin.
- A15: a newly opened write on the sandbox pin leaves a ``reviewer_sandbox_write`` audit row.
- A16 / A19: AI drafts per reviewer ACCOUNT, per product, per type: one success or three calls.
- A17: "Hoàn tác: điền lại" refused by name; the fill flag says off for a reviewer.
- A20: Duyệt on a sample-shop agent card refused before any run exists.

Fixtures: the slice 1 world (``tests/unit/test_reviewer_seller_routes.py``).
"""

from __future__ import annotations

import base64
import json
import uuid
from typing import Any

import pytest
from sqlalchemy import func, select

from juli_backend.api import reviewer as reviewer_gate
from juli_backend.models.models import ActionCard, Product, WorkflowRun
from juli_backend.models.ops import OpsAuditLog
from juli_backend.models.run_changes import ShopRule
from juli_backend.services.reviewer import draft_quota
from tests.support import reviewer as rv
from tests.support.api import client_for
from tests.support.builders import utc_now_naive
from tests.unit import test_reviewer_seller_routes as base
from tests.unit.test_reviewer_no_write import _snapshot
from tests.unit.test_reviewer_sample_shopee import _foreign_changes, _rows
from tests.unit.test_reviewer_seller_routes import DEMO, _app, _fill, _served

no_network = base.no_network
uuid_params_on_sqlite = base.uuid_params_on_sqlite
postgres_only_pages = base.postgres_only_pages
reviewer_env = base.reviewer_env
world = base.world
published = base.published
tripwire = base.tripwire
drafts = base.drafts
analyses = base.analyses
resumed = base.resumed

_R = "juli_backend.api.routes."
EXPORT = "/v1/me/export"
BOARD = f"{DEMO}/board"


def _owner(world: Any) -> dict[str, str]:
    """The sandbox shop's own seller."""
    return {
        "Authorization": f"Bearer {rv.token(world.sandbox_owner_id, platform=None)}",
        "X-Shop-Id": str(world.sandbox_id),
    }


def _no_pin(world: Any) -> dict[str, str]:
    return {"Authorization": f"Bearer {rv.token(world.reviewer_id)}"}


async def _audits(session, action: str) -> list[OpsAuditLog]:
    rows = await session.execute(select(OpsAuditLog).where(OpsAuditLog.action == action))
    return list(rows.scalars().all())


async def _claim_draft(session, shop_id: uuid.UUID, user_id: uuid.UUID, ref: str) -> None:
    now = utc_now_naive()
    attempt = await draft_quota.claim(
        session, shop_id, draft_quota.COVER, ref, user_id=user_id, now=now
    )
    assert attempt == 1
    await draft_quota.succeeded(session, shop_id, draft_quota.COVER, ref, user_id=user_id, now=now)
    await session.commit()


# -- A13: the data export ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pin", "shop_name"), [("sample", "Dữ liệu mẫu"), ("sandbox", "Juli Sandbox VN")]
)
async def test_a_live_pin_reviewer_exports_its_account_and_that_shop_only(
    session, world, published, tripwire, pin, shop_name
):
    shop_id = world.shop_id(pin)
    await _claim_draft(session, shop_id, world.reviewer_id, "1001")
    before = await _snapshot(session, reviewer_id=world.reviewer_id)
    async with client_for(_app(session)) as client:
        response = await client.get(EXPORT, headers=world.headers(pin))
    assert response.status_code == 200, response.text
    assert response.headers["content-disposition"].startswith("attachment;")
    payload = response.json()
    assert payload["account"]["id"] == str(world.reviewer_id)
    assert [s["name"] for s in payload["shops"]] == [shop_name]
    data = payload["shops"][0]["data"]
    stored = await session.scalar(
        select(func.count()).select_from(Product).where(Product.shop_id == shop_id)
    )
    assert len(data["products"]["rows"]) == stored and stored > 0
    assert "action_cards" in data and "rules" in data
    assert all(not r["rule_key"].startswith("reviewer_draft_") for r in data["rules"]["rows"])
    assert "reviewer_draft" not in response.text
    for other in ("masked", "sample", "sandbox"):
        if other != pin:
            assert str(world.shop_id(other)) not in response.text
    assert await _snapshot(session, reviewer_id=world.reviewer_id) == before
    assert published == [] and not tripwire.hits


async def test_the_masked_pin_and_no_pin_are_refused_the_export(session, world, monkeypatch):
    async with client_for(_app(session)) as client:
        masked = await client.get(EXPORT, headers=world.headers("masked"))
        monkeypatch.delenv("REVIEWER_SHOP_IDS")
        rv.reset_caches()
        nopin = await client.get(EXPORT, headers=_no_pin(world))
    assert masked.status_code == 403 and masked.headers["x-juli-reviewer-denied"] == "read_only"
    assert nopin.status_code == 403 and nopin.headers["x-juli-reviewer-denied"] == "shop"
    [refused] = await _audits(session, "reviewer_read_refused")
    assert refused.after["reason"] == "export_masked_pin"
    assert refused.after["endpoint"] == _R + "me:get_export"


async def test_a_sellers_export_is_unchanged_but_for_the_draft_limit_rows(session, world):
    sid = world.sandbox_id
    session.add(
        ShopRule(
            shop_id=sid,
            rule_key="tone_of_voice",
            scope_ref="",
            value={"text": "thân thiện"},
            set_by="seller",
            set_at=utc_now_naive(),
        )
    )
    await session.commit()
    await _claim_draft(session, sid, world.reviewer_id, "1730000000000000001")
    async with client_for(_app(session)) as client:
        response = await client.get(EXPORT, headers=_owner(world))
    assert response.status_code == 200, response.text
    shops = response.json()["shops"]
    assert [s["name"] for s in shops] == ["Juli Sandbox VN"]
    keys = [r["rule_key"] for r in shops[0]["data"]["rules"]["rows"]]
    assert keys == ["tone_of_voice"]
    assert "reviewer_draft" not in response.text


# -- A14: board reset and the imported cards on the sample pin ---------------------------------


def _sheet() -> bytes:
    from tests.unit.test_shopee_reco_board_sync import _xlsx

    return _xlsx()


class _Same:
    def __init__(self, session: Any) -> None:
        self.session = session

    def __call__(self) -> _Same:
        return self

    async def __aenter__(self) -> Any:
        return self.session

    async def __aexit__(self, *exc: Any) -> None:
        return None


async def test_the_sample_reviewer_resets_and_imports_the_board_like_its_owner(
    session, world, published, tripwire, monkeypatch
):
    from juli_backend.database import database as db
    from juli_backend.services.planned_changes import import_job

    started: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(db, "_session_factory", _Same(session))
    monkeypatch.setattr(import_job, "spawn", lambda *a, **kw: started.append((a, kw)))
    sid = world.sample_id
    headers = world.headers("sample")
    body = {"file_b64": base64.b64encode(_sheet()).decode()}
    before = await _rows(session, reviewer_id=world.reviewer_id)
    async with client_for(_app(session)) as client:
        reset = await client.post(f"{BOARD}/reset", json={"confirm": True}, headers=headers)
        assert reset.status_code == 200, reset.text
        assert (await client.get(f"{BOARD}/external-import/status", headers=headers)).json()[
            "data"
        ] is None
        preview = await client.post(f"{BOARD}/external-import/preview", json=body, headers=headers)
        assert preview.status_code == 200, preview.text
        token = preview.json()["data"]["token"]
        commit = await client.post(
            f"{BOARD}/external-import/commit", json={**body, "token": token}, headers=headers
        )
        assert commit.status_code == 202, commit.text
        [(args, kwargs)] = started
        assert kwargs == {"sample_reviewer": True}
        factory, shop_id, user_id, job, raw, tok = args
        assert shop_id == sid and user_id == world.reviewer_id
        # the background job: no platform or model client, Juli rows of the sample shop only
        from juli_backend.integrations.tiktok.reviewer_scope import reviewer_session

        with reviewer_session():
            done = await import_job.run(factory, shop_id, user_id, job, raw, tok, **kwargs)
        assert done["status"] == "done", done
        assert done["result"]["created"] >= 1
        status = await client.get(f"{BOARD}/external-import/status", headers=headers)
    assert status.status_code == 200 and status.json()["data"]["status"] == "done"
    after = await _rows(session, reviewer_id=world.reviewer_id)
    assert _foreign_changes(before, after, sid) == []
    assert published == [] and not tripwire.hits
    audited = [r.after["endpoint"] for r in await _audits(session, "reviewer_sample_write")]
    assert _R + "demo_shopee_board:reset_board" in audited
    assert _R + "demo_shopee_board:commit_external" in audited


@pytest.mark.parametrize("pin", ["masked", "nopin"])
async def test_the_board_routes_stay_refused_off_the_sample_pin(
    session, world, published, tripwire, monkeypatch, pin
):
    if pin == "nopin":
        monkeypatch.delenv("REVIEWER_SHOP_IDS")
        rv.reset_caches()
        headers = _no_pin(world)
    else:
        headers = world.headers(pin)
    body = {"file_b64": base64.b64encode(_sheet()).decode()}
    before = await _snapshot(session, reviewer_id=world.reviewer_id)
    async with client_for(_app(session)) as client:
        for method, path, payload in (
            ("POST", f"{BOARD}/reset", {"confirm": True}),
            ("POST", f"{BOARD}/external-import/preview", body),
            ("POST", f"{BOARD}/external-import/commit", {**body, "token": "x" * 16}),
            ("GET", f"{BOARD}/external-import/status", None),
        ):
            response = await client.request(method, path, json=payload, headers=headers)
            assert response.status_code == 403, (path, response.text)
    assert await _snapshot(session, reviewer_id=world.reviewer_id) == before
    assert published == [] and not tripwire.hits


async def test_the_sample_shops_owner_is_still_refused_the_board(session, world):
    """Non-reviewer rules unchanged: the sample shop stays refused to everyone but its reviewer."""
    from juli_backend.database import Shop

    owner = (await session.execute(select(Shop.user_id).where(Shop.id == world.sample_id))).scalar()
    headers = {
        "Authorization": f"Bearer {rv.token(owner, platform=None)}",
        "X-Shop-Id": str(world.sample_id),
    }
    async with client_for(_app(session)) as client:
        reset = await client.post(f"{BOARD}/reset", json={"confirm": True}, headers=headers)
    assert reset.status_code == 403, reset.text
    assert reset.json()["detail"]["code"] == "board_reviewer_refused"


async def test_the_connector_recheck_stays_refused_on_every_pin(session, world):
    key = ("POST", _R + "demo_shopee_reco_execution:post_reconcile")
    assert key in reviewer_gate.HELD_ROUTES
    assert key not in reviewer_gate.LIVE_PIN_ENDPOINTS | reviewer_gate.ALLOWED_ENDPOINTS


# -- A15: the sandbox pin's newly opened writes are audited --------------------------------------


async def test_every_newly_opened_sandbox_write_that_answers_leaves_an_audit_row(
    session, world, published
):
    writes = [
        r
        for r in _served()
        if r.key in reviewer_gate.LIVE_PIN_WRITE_ENDPOINTS
        and r.key != ("PUT", _R + "demo_content_analysis:upload_content_chunk")
    ]
    assert len(writes) == len(reviewer_gate.LIVE_PIN_WRITE_ENDPOINTS) - 1
    answered: list[str] = []
    async with client_for(_app(session)) as client:
        for route in writes:
            response = await client.request(
                route.method,
                _fill(route.path),
                headers=world.headers("sandbox"),
                json=None if route.method == "GET" else {},
            )
            assert "x-juli-reviewer-denied" not in response.headers, route.path
            if response.status_code < 400:
                answered.append(route.endpoint)
    audited = [r.after["endpoint"] for r in await _audits(session, "reviewer_sandbox_write")]
    assert answered, "no newly opened write answered on the sandbox pin"
    # every write that answered has its row (one per request; the test session keeps the rows of
    # requests the route then refused too), and only the newly opened writes are audited
    assert set(answered) <= set(audited)
    assert len(audited) == len(set(audited))
    assert set(audited) <= {endpoint for _, endpoint in reviewer_gate.LIVE_PIN_WRITE_ENDPOINTS}
    rows = await _audits(session, "reviewer_sandbox_write")
    assert {r.shop_id for r in rows} == {world.sandbox_id}
    assert all(set(r.after) == {"platform", "method", "endpoint", "path"} for r in rows)
    from juli_backend.services.ops import audit

    assert audit.kind_of(audit.ACTION_REVIEWER_SANDBOX_WRITE) == audit.KIND_CONFIG


async def test_a_seller_write_on_the_sandbox_shop_is_not_audited_as_a_reviewer(
    session, world, published
):
    async with client_for(_app(session)) as client:
        await client.post(
            "/v1/executions",
            json={"approval_id": "a-1", "tool_name": "noop.ping", "payload": {}},
            headers=_owner(world),
        )
    assert await _audits(session, "reviewer_sandbox_write") == []


# -- A16 / A19: drafts per reviewer account ----------------------------------------------------


async def _second_reviewer(session) -> uuid.UUID:
    return await rv.make_reviewer(session, email="shopee-review-2@app-juli.com")


def _as(world: Any, reviewer_id: uuid.UUID, pin: str) -> dict[str, str]:
    return {**world.headers(pin), "Authorization": f"Bearer {rv.token(reviewer_id)}"}


@pytest.mark.parametrize("kind", ["cover", "description"])
async def test_a_new_reviewer_account_gets_a_fresh_draft_allowance(session, world, drafts, kind):
    url = f"{DEMO}/builder/drafts/{kind}"
    second = await _second_reviewer(session)
    async with client_for(_app(session)) as client:
        first = await client.post(url, json={"item_id": "1001"}, headers=world.headers("sample"))
        again = await client.post(url, json={"item_id": "1001"}, headers=world.headers("sample"))
        fresh = await client.post(
            url, json={"item_id": "1001"}, headers=_as(world, second, "sample")
        )
    assert first.status_code == 200 and fresh.status_code == 200, (first.text, fresh.text)
    assert again.status_code == 403
    assert again.headers["x-juli-reviewer-denied"] == "sample_llm_quota"
    assert drafts.calls == 2


@pytest.mark.parametrize("kind", ["cover", "description"])
async def test_three_failed_drafts_end_the_allowance_with_no_fourth_model_call(
    session, world, drafts, kind
):
    url = f"{DEMO}/builder/drafts/{kind}"
    headers = world.headers("sample")
    drafts.fail = True
    async with client_for(_app(session)) as client:
        codes = [
            (await client.post(url, json={"item_id": "1001"}, headers=headers)).status_code
            for _ in range(5)
        ]
    assert codes == [422, 422, 422, 403, 403]
    assert drafts.calls == 3


async def test_a_success_after_a_failure_ends_the_allowance(session, world, drafts):
    url = f"{DEMO}/builder/drafts/cover"
    headers = world.headers("sample")
    async with client_for(_app(session)) as client:
        drafts.fail = True
        failed = await client.post(url, json={"item_id": "1001"}, headers=headers)
        drafts.fail = False
        done = await client.post(url, json={"item_id": "1001"}, headers=headers)
        again = await client.post(url, json={"item_id": "1001"}, headers=headers)
    assert (failed.status_code, done.status_code, again.status_code) == (422, 200, 403)
    assert drafts.calls == 2


async def test_the_title_draft_is_counted_per_account(session, world, monkeypatch, tripwire):
    from juli_backend.api.routes import shopee_builder_common as common
    from juli_backend.services.shopee_builder import drafts as drafting

    calls: list[int] = []

    class _M:
        model = "stub-model"

    async def _client(_session: Any, _shop_id: Any) -> _M:
        return _M()

    async def _titles(client: Any, facts: Any, kws: Any, **_: Any) -> dict[str, Any]:
        calls.append(1)
        title = str(facts.title)
        return {"drafts": [{"title": title, "note": "live", "chars": len(title)}]}

    monkeypatch.setattr(common, "get_client", _client)
    monkeypatch.setattr(drafting, "draft_titles", _titles)
    second = await _second_reviewer(session)
    url = f"{DEMO}/builder/drafts/title"
    body = {"item_id": "1001", "count": 3, "regenerate": True}
    async with client_for(_app(session)) as client:
        first = await client.post(url, json=body, headers=world.headers("sample"))
        again = await client.post(url, json=body, headers=world.headers("sample"))
        fresh = await client.post(url, json=body, headers=_as(world, second, "sample"))
    assert first.status_code != 403 and fresh.status_code != 403, (first.text, fresh.text)
    assert again.status_code == 403 and again.headers["x-juli-reviewer-denied"] == (
        "sample_llm_quota"
    )
    assert len(calls) == 2


async def test_a_new_reviewer_account_gets_its_own_upload_and_redraft(
    session, world, analyses, resumed
):
    from tests.unit.test_reviewer_seller_routes import SANDBOX_PRODUCT, _open, _send

    second = await _second_reviewer(session)
    async with client_for(_app(session)) as client:
        for reviewer_id in (world.reviewer_id, second):
            headers = _as(world, reviewer_id, "sandbox")
            opened = await _open(client, headers, SANDBOX_PRODUCT)
            assert opened.status_code == 201, opened.text
            assert (await _send(client, headers, opened)).status_code == 200
            refused = await _open(client, headers, SANDBOX_PRODUCT)
            assert refused.status_code == 403
    assert len(analyses) == 2


async def test_an_upload_the_limit_refuses_ends_failed_and_frees_its_in_flight_slot(
    session, world, analyses, monkeypatch
):
    """FX4 (verifier finding 9)."""
    from juli_backend.models.content_analysis import ContentAnalysis
    from tests.unit.test_reviewer_seller_routes import SANDBOX_PRODUCT, _open, _send

    monkeypatch.setenv("CONTENT_ANALYSIS_MAX_IN_FLIGHT", "2")
    headers = world.headers("sandbox")
    async with client_for(_app(session)) as client:
        first = await _open(client, headers, SANDBOX_PRODUCT)
        second = await _open(client, headers, SANDBOX_PRODUCT)  # opened before the first ends
        assert (await _send(client, headers, first)).status_code == 200
        late = await _send(client, headers, second)
        assert late.status_code == 403
        assert late.headers["x-juli-reviewer-denied"] == "sandbox_llm_quota"
        row_id = uuid.UUID(second.json()["data"]["analysis"]["id"])
        # the refused upload no longer holds an in-flight slot: another product still opens
        other = await _open(client, headers, "1730000000000000009")
    session.expire_all()
    row = await session.get(ContentAnalysis, row_id)
    assert row.status == "failed" and row.error_code == "reviewer_draft_limit"
    assert row.storage_key is None
    assert other.status_code == 201, other.text
    assert len(analyses) == 1


async def _content_card(session, shop_id: uuid.UUID, product_id: uuid.UUID, key: str) -> uuid.UUID:
    card = ActionCard(
        id=uuid.uuid4(),
        shop_id=shop_id,
        workflow_key=key,
        subject_type="product",
        subject_id=str(product_id),
        priority=1,
        severity="medium",
        title="Kịch bản video",
        description="Kịch bản video",
        recommendation_payload=rv.card_payload(),
        status="active",
        surfaced_at=rv.naive_now(),
        computed_at=rv.naive_now(),
        revision=1,
    )
    session.add(card)
    await session.commit()
    return card.id


async def test_the_first_content_draft_after_duyet_is_counted_per_account(
    session, world, monkeypatch, tripwire
):
    """#57: Duyệt on a content card queues the paid first draft -- one per product per account."""
    from juli_backend.api.routes import demo_execution

    queued: list[uuid.UUID] = []
    monkeypatch.setattr(
        demo_execution, "_enqueue_run_agent_workflow", lambda run_id: queued.append(run_id) or "t"
    )
    sid = world.sandbox_id
    product_id = (
        await session.execute(select(Product.id).where(Product.shop_id == sid))
    ).scalar_one()
    video = await _content_card(session, sid, product_id, "content_video")
    live = await _content_card(session, sid, product_id, "content_live")
    async with client_for(_app(session)) as client:
        first = await client.post(
            f"/v1/demo/decisions/{video}/approve", headers=world.headers("sandbox")
        )
        assert first.status_code == 202, first.text
        again = await client.post(
            f"/v1/demo/decisions/{live}/approve", headers=world.headers("sandbox")
        )
    assert again.status_code == 403, again.text
    assert again.headers["x-juli-reviewer-denied"] == "sandbox_llm_quota"
    session.expire_all()
    card = await session.get(ActionCard, live)
    assert card.status == "active"
    runs = (await session.execute(select(WorkflowRun.action_card_id))).scalars().all()
    assert runs == [video] and len(queued) == 1


# -- A17: revert-fill refused by name; the fill flag says off ----------------------------------


async def test_revert_fill_is_refused_by_name_and_the_fill_flag_is_off_for_a_reviewer(
    session, world, published, tripwire
):
    from tests.unit.test_reviewer_sample_shopee import REC

    card = uuid.uuid4()
    async with client_for(_app(session)) as client:
        refused = await client.post(f"{REC}/{card}/revert-fill", headers=world.headers("sample"))
        flag = await client.get("/v1/demo/connector-fill", headers=world.headers("sample"))
        seller_flag = await client.get("/v1/demo/connector-fill", headers=_owner(world))
    assert refused.status_code == 403
    assert refused.headers["x-juli-reviewer-denied"] == "read_only"
    key = ("POST", _R + "demo_shopee_recommendations:recommendation_revert_fill")
    assert "Connector fill is off for reviewers" in reviewer_gate.CLOSED_ROUTES[key]
    [row] = await _audits(session, "reviewer_write_refused")
    assert row.after["endpoint"] == key[1]
    assert flag.json()["data"]["enabled"] is False
    assert seller_flag.json()["data"]["enabled"] is True  # CONNECTOR_FILL_LISTING=1: unchanged
    assert published == [] and not tripwire.hits


# -- A20: Duyệt on a sample agent card ---------------------------------------------------------


async def test_duyet_on_a_sample_agent_card_is_refused_before_any_run(
    session, world, published, tripwire
):
    before = await _snapshot(session, reviewer_id=world.reviewer_id)
    async with client_for(_app(session)) as client:
        refused = await client.post(
            f"/v1/demo/decisions/{world.sample_card_id}/approve", headers=world.headers("sample")
        )
        me_sample = await client.get("/v1/reviewer/me", headers=world.headers("sample"))
        me_sandbox = await client.get("/v1/reviewer/me", headers=world.headers("sandbox"))
    assert refused.status_code == 403, refused.text
    assert refused.headers["x-juli-reviewer-denied"] == "sample_agent_card"
    assert await _snapshot(session, reviewer_id=world.reviewer_id) == before
    assert (await session.execute(select(WorkflowRun))).scalars().all() == []
    card = await session.get(ActionCard, world.sample_card_id)
    assert card.status == "active"
    [row] = await _audits(session, "reviewer_write_refused")
    assert row.after["reason"] == "sample_agent_card"
    assert await _audits(session, "reviewer_sample_write") == []
    assert me_sample.json()["agent_card_approve"] is False
    assert me_sandbox.json()["agent_card_approve"] is True
    assert published == [] and not tripwire.hits


def test_the_quota_rows_never_reach_a_seller_rule_key():
    from juli_backend.services.shop_rules.rules import RULE_KEYS

    assert not any(key.startswith(draft_quota.RULE_PREFIX) for key in RULE_KEYS)
    assert all(len(draft_quota.RULE_PREFIX + kind) <= 40 for kind in draft_quota.KINDS)
    long_ref = "9" * 300
    scope = draft_quota._scope(uuid.uuid4(), long_ref, "ok")
    assert len(scope) <= 100
    assert json.dumps(scope)
