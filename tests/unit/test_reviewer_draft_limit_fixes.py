"""batch-1201 slice 4 fix (verifier findings on s4): the reviewer's draft limit and audit rows.

- X1 (F1): resending the last upload chunk after the upload succeeded answers the seller's 409
  and keeps the file and the analysis; only an upload still ``awaiting_upload`` is closed.
- X2 (F2): a provider error or a non-JSON answer is a model call, so it counts as an attempt
  (title, cover, description): never a fourth call. A refusal before the call gives it back.
- X5 (A18): the sample pin's ``all_shops`` Excel exports hold the sample shop only.
- X6 (F5): the sample reviewer's audit row is committed at the shop entry, like the sandbox one.

Fixtures: the slice 1 world (``tests/unit/test_reviewer_seller_routes.py``).
"""

from __future__ import annotations

import io
import uuid
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.ops import OpsAuditLog
from juli_backend.services.shopee_builder import llm
from tests.support.api import client_for
from tests.unit import test_reviewer_seller_routes as base
from tests.unit.test_reviewer_seller_routes import DEMO, _app

no_network = base.no_network
uuid_params_on_sqlite = base.uuid_params_on_sqlite
postgres_only_pages = base.postgres_only_pages
reviewer_env = base.reviewer_env
world = base.world
published = base.published
tripwire = base.tripwire
analyses = base.analyses

REC = f"{DEMO}/recommendations"


async def _audits(session, action: str) -> list[OpsAuditLog]:
    rows = await session.execute(select(OpsAuditLog).where(OpsAuditLog.action == action))
    return list(rows.scalars().all())


# -- X1: a repeated last chunk after the upload succeeded -------------------------------------


@pytest.mark.parametrize("state", ["queued", "done"])
async def test_a_repeated_last_chunk_after_success_answers_409_and_keeps_the_analysis(
    session, world, analyses, state
):
    from juli_backend.models.content_analysis import ContentAnalysis
    from juli_backend.services.content_analysis import settings, storage
    from tests.unit.test_reviewer_seller_routes import SANDBOX_PRODUCT, _open, _send

    headers = world.headers("sandbox")
    async with client_for(_app(session)) as client:
        opened = await _open(client, headers, SANDBOX_PRODUCT)
        assert opened.status_code == 201, opened.text
        first = await _send(client, headers, opened)
        assert first.status_code == 200, first.text
        row_id = uuid.UUID(opened.json()["data"]["analysis"]["id"])
        session.expire_all()
        row = await session.get(ContentAnalysis, row_id)
        assert row.status == "queued"
        if state == "done":
            row.status = "done"
            await session.commit()
        key = row.storage_key
        again = await _send(client, headers, opened)  # the answer to the last chunk was lost
    assert again.status_code == 409, again.text
    assert again.json()["detail"]["code"] == "not_uploading"
    assert "x-juli-reviewer-denied" not in again.headers
    session.expire_all()
    row = await session.get(ContentAnalysis, row_id)
    assert row.status == state and row.error_code is None
    assert row.storage_key == key and key is not None
    assert storage.path_of(settings(), key).exists()
    assert len(analyses) == 1
    assert await _audits(session, "reviewer_write_refused") == []


async def test_the_sellers_repeated_last_chunk_answers_the_same_409(session, world, analyses):
    from tests.unit.test_reviewer_export_board_drafts import _owner
    from tests.unit.test_reviewer_seller_routes import SANDBOX_PRODUCT, _open, _send

    headers = _owner(world)
    async with client_for(_app(session)) as client:
        opened = await _open(client, headers, SANDBOX_PRODUCT)
        assert (await _send(client, headers, opened)).status_code == 200
        again = await _send(client, headers, opened)
    assert again.status_code == 409 and again.json()["detail"]["code"] == "not_uploading"


# -- X2: a failed model call counts as an attempt ---------------------------------------------


@pytest.fixture
def failing_model(monkeypatch) -> dict[str, Any]:
    """The cover / description / title drafters reach the model, which fails as ``reason``."""
    from juli_backend.api.routes import shopee_builder_common as common
    from juli_backend.services.shopee_builder import drafts as drafting

    state: dict[str, Any] = {"calls": 0, "reason": llm.REASON_PROVIDER}

    class _Model:
        model = "stub-model"

    async def _client(_session: Any, _shop_id: Any) -> _Model:
        return _Model()

    async def _draft(client: Any, facts: Any, *args: Any, **_: Any) -> dict[str, Any]:
        state["calls"] += 1
        raise llm.LLMUnavailable(state["reason"], "stub")

    monkeypatch.setattr(common, "get_client", _client)
    for name in ("draft_overlays", "draft_descriptions", "draft_titles"):
        monkeypatch.setattr(drafting, name, _draft)
    return state


def _draft_body(kind: str) -> dict[str, Any]:
    if kind == "title":
        return {"item_id": "1001", "count": 3, "regenerate": True}
    return {"item_id": "1001"}


@pytest.mark.parametrize("reason", [llm.REASON_PROVIDER, llm.REASON_BAD_OUTPUT])
@pytest.mark.parametrize("kind", ["title", "cover", "description"])
async def test_a_failed_model_call_counts_and_never_makes_a_fourth_call(
    session, world, failing_model, kind, reason
):
    failing_model["reason"] = reason
    url = f"{DEMO}/builder/drafts/{kind}"
    headers = world.headers("sample")
    async with client_for(_app(session)) as client:
        answers = [
            await client.post(url, json=_draft_body(kind), headers=headers) for _ in range(5)
        ]
    assert [a.status_code for a in answers] == [503, 503, 503, 403, 403], [
        a.text[:120] for a in answers
    ]
    assert answers[0].json()["detail"]["reason"] == reason
    assert answers[3].headers["x-juli-reviewer-denied"] == "sample_llm_quota"
    assert failing_model["calls"] == 3


@pytest.mark.parametrize("kind", ["title", "cover", "description"])
async def test_a_model_switched_off_before_the_call_gives_the_attempt_back(
    session, world, monkeypatch, kind
):
    from juli_backend.api.routes import shopee_builder_common as common

    async def _off(_session: Any, _shop_id: Any) -> Any:
        raise common.llm_off(llm.LLMUnavailable(llm.REASON_SWITCH))

    monkeypatch.setattr(common, "get_client", _off)
    url = f"{DEMO}/builder/drafts/{kind}"
    headers = world.headers("sample")
    async with client_for(_app(session)) as client:
        codes = [
            (await client.post(url, json=_draft_body(kind), headers=headers)).status_code
            for _ in range(5)
        ]
    assert codes == [503] * 5
    assert await _audits(session, "reviewer_write_refused") == []


# -- X5: the sample pin's all-shops Excel exports ---------------------------------------------


def _cells(content: bytes) -> str:
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(content), read_only=True)
    return "\n".join(
        str(value)
        for sheet in book.worksheets
        for row in sheet.iter_rows(values_only=True)
        for value in row
        if value is not None
    )


@pytest.mark.parametrize("export", ["tong-quan", "ke-hoach"])
async def test_the_sample_all_shops_export_holds_the_sample_shop_only(
    session, world, monkeypatch, tripwire, export
):
    from juli_backend.api.routes import demo_shopee_analytics
    from juli_backend.models.models import Shop

    every_shop: list[str] = []

    async def _all(*args: Any, **kwargs: Any) -> Any:
        every_shop.append(export)
        raise AssertionError("the every-shop export is the seller's, never the reviewer's")

    monkeypatch.setattr(demo_shopee_analytics, "export_tong_quan_all", _all)
    monkeypatch.setattr(demo_shopee_analytics, "export_ke_hoach_all", _all)
    names = {
        pin: (await session.get(Shop, world.shop_id(pin))).shop_name
        for pin in ("masked", "sample", "sandbox")
    }
    url = f"{DEMO}/exports/{export}.xlsx?all_shops=true"
    async with client_for(_app(session)) as client:
        response = await client.get(url, headers=world.headers("sample"))
    assert response.status_code == 200, response.text[:300]
    assert every_shop == []
    cells = _cells(response.content)
    assert names["sample"] in cells
    assert names["masked"] not in cells and names["sandbox"] not in cells
    for pin in ("masked", "sandbox"):
        assert str(world.shop_id(pin)) not in cells
    assert not tripwire.hits


# -- X6: the sample reviewer's audit row commits at the shop entry -----------------------------


@pytest.mark.parametrize(
    ("method", "url", "expected"),
    [
        ("POST", "/v1/action-cards/refresh", 202),
        ("GET", "/v1/recommendations", 200),
        ("POST", f"{REC}/plan/refresh-base", None),  # refused by the route, no commit
    ],
)
async def test_the_sample_reviewers_audit_row_survives_a_route_that_never_commits(
    session, world, published, tripwire, method, url, expected
):
    async with client_for(_app(session)) as client:
        response = await client.request(method, url, headers=world.headers("sample"))
    if expected is None:
        assert 400 <= response.status_code < 500, response.text
        assert "x-juli-reviewer-denied" not in response.headers
    else:
        assert response.status_code == expected, response.text
    await session.rollback()  # what the end of the request does to anything not committed
    rows = await _audits(session, "reviewer_sample_write")
    assert [(r.shop_id, r.after["method"]) for r in rows] == [(world.sample_id, method)]
    assert not tripwire.hits
