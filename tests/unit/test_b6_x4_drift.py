"""Batch 6 T6-G (B6-11a / B6-11b): one drift destination for both platforms.

- B6-11a: ``DriftReport`` takes an OPTIONAL soft-drift count; old Connectors (no field) and new
  ones both pass this backend, while the backend before migration 146 refuses the field (422,
  ``extra="forbid"``): the Connector may send it only to a backend that accepts it.
  The count is kept per (shop, platform, dataset) on ``ingest_dataset_status``; NULL = never
  counted (unknown), never a made-up 0.
- B6-11b: a TikTok hard drift (a field the mapper needs is gone from the dataset's own search
  answer) writes the SAME status row through the SAME ``report_drift`` path, with the TikTok API
  version as ``source_version``, and stops that dataset inside the TikTok sync (zero rows handed
  off; TikTok never passes the gateway 409). A clean read of the same or a newer version clears
  it, an older version never does -- the Shopee rules. A missing optional field or an
  unexpected field is soft: counted, never a stop.
- the TikTok datasets live in ``mapping.API_DATASETS`` (one place, beside ``DATASETS``), never
  in the gateway's ``DATASETS``: the Connector cannot post them and ``dataset_status`` output
  is unchanged for both platforms (no "never received" TikTok entries).

SQLite here; the Postgres run of migration 146 is ``tests/integration/test_b6_x4_soft_drift_db``.
"""

from __future__ import annotations

import importlib.util
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import pytest
import requests
from pydantic import ValidationError, create_model
from sqlalchemy import select

from juli_backend.integrations import schema_drift
from juli_backend.integrations.tiktok import client as tiktok_client
from juli_backend.integrations.tiktok import schema_expectations as sx
from juli_backend.integrations.tiktok.constants import (
    INVENTORY_SEARCH_PATH,
    ORDER_SEARCH_PATH,
    PRODUCT_SEARCH_PATH,
)
from juli_backend.models.ingest import IngestDatasetStatus
from juli_backend.services import ingest as svc
from juli_backend.services.ingest import mapping
from juli_backend.services.ingest.schemas import DriftReport
from juli_backend.services.ingest.status import DRIFT_SOURCE_API
from juli_backend.workers.services.polling import orchestrate
from juli_backend.workers.services.polling.sync import SyncOutcome
from tests.support.builders import make_tenant

REPO = Path(__file__).resolve().parents[2]
MIGRATION = (
    REPO / "backend/src/juli_backend/database/migrations/versions/146_b1206_ingest_soft_drift.py"
)
NOW = datetime(2026, 12, 7, 3, 0)
ORDERS_VERSION = ORDER_SEARCH_PATH.split("/")[2]


@pytest.fixture(autouse=True)
def _fresh_drift_log():
    schema_drift.reset_seen()
    yield
    schema_drift.reset_seen()


# -- B6-11a: the optional soft count on DriftReport ------------------------------------------


def _report(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "platform": "shopee",
        "dataset": "traffic_overview",
        "state": "ok",
        "source_version": "0.3.40",
    }
    body.update(over)
    return body


def test_old_and_new_connectors_both_pass_the_new_backend():
    old = DriftReport.model_validate(_report())
    assert old.soft_drift is None  # an old Connector sends no count: unknown, not 0
    new = DriftReport.model_validate(_report(soft_drift=3))
    assert new.soft_drift == 3
    assert DriftReport.model_validate(_report(soft_drift=0)).soft_drift == 0


@pytest.mark.parametrize("bad", [-1, 100_001, "x", 1.5])
def test_the_soft_count_is_a_bounded_whole_number(bad):
    with pytest.raises(ValidationError) as exc:
        DriftReport.model_validate(_report(soft_drift=bad))
    assert exc.value.errors()[0]["loc"] == ("soft_drift",)


def test_unknown_fields_are_still_refused():
    with pytest.raises(ValidationError) as exc:
        DriftReport.model_validate(_report(soft_drift_fields=["a"]))
    assert exc.value.errors()[0]["type"] == "extra_forbidden"


def test_the_backend_before_146_refuses_the_field_so_the_connector_must_gate_on_version():
    """The schema as deployed before this slice (same fields, no ``soft_drift``, extra=forbid):
    a new Connector sending the count to it gets the route's 422 (``_validation_error``)."""
    fields: dict[str, Any] = {
        name: (info.annotation, info)
        for name, info in DriftReport.model_fields.items()
        if name != "soft_drift"
    }
    old_backend = create_model(
        "DriftReportBefore146", __config__=DriftReport.model_config, **fields
    )
    old_backend.model_validate(_report())  # an old Connector: fine on both
    with pytest.raises(ValidationError) as exc:
        old_backend.model_validate(_report(soft_drift=2))
    assert exc.value.errors()[0]["type"] == "extra_forbidden"


# -- B6-11a: the count on ingest_dataset_status ----------------------------------------------


async def _row(session, shop_id, platform, dataset) -> IngestDatasetStatus | None:
    return (
        await session.execute(
            select(IngestDatasetStatus)
            .where(
                IngestDatasetStatus.shop_id == shop_id,
                IngestDatasetStatus.platform == platform,
                IngestDatasetStatus.dataset == dataset,
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def test_soft_counts_add_up_per_shop_and_dataset_and_stay_null_until_counted(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    _, other = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    report = DriftReport.model_validate(_report())
    await svc.report_drift(session, shop_id=shop.id, report=report, now=NOW)
    row = await _row(session, shop.id, "shopee", "traffic_overview")
    assert row is not None and row.soft_drift_count is None and row.soft_drift_at is None

    counted = DriftReport.model_validate(_report(soft_drift=2))
    await svc.report_drift(session, shop_id=shop.id, report=counted, now=NOW)
    await svc.report_drift(
        session, shop_id=shop.id, report=counted.model_copy(update={"soft_drift": 0}), now=NOW
    )
    await svc.report_drift(session, shop_id=shop.id, report=counted, now=NOW)
    await svc.report_drift(session, shop_id=other.id, report=counted, now=NOW)
    await svc.report_drift(
        session,
        shop_id=shop.id,
        report=counted.model_copy(update={"dataset": "item_by_source", "soft_drift": 0}),
        now=NOW,
    )
    row = await _row(session, shop.id, "shopee", "traffic_overview")
    assert (row.soft_drift_count, row.soft_drift_at) == (4, NOW)
    assert (await _row(session, other.id, "shopee", "traffic_overview")).soft_drift_count == 2
    zero = await _row(session, shop.id, "shopee", "item_by_source")
    assert (zero.soft_drift_count, zero.soft_drift_at) == (0, None)  # counted, none seen


async def test_a_soft_count_never_touches_the_hard_flag_and_an_older_version_counts_nothing(
    session,
):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    hard = DriftReport.model_validate(
        _report(state="drift", source_version="0.3.40", missing=["ads:money_scale"])
    )
    await svc.report_drift(session, shop_id=shop.id, report=hard, now=NOW)
    older = DriftReport.model_validate(_report(source_version="0.3.9", soft_drift=5))
    await svc.report_drift(session, shop_id=shop.id, report=older, now=NOW)
    row = await _row(session, shop.id, "shopee", "traffic_overview")
    assert (row.drift_state, row.drift_source_version, row.soft_drift_count) == (
        "drift",
        "0.3.40",
        None,
    )
    same = DriftReport.model_validate(
        _report(state="drift", source_version="0.3.40", missing=["ads:money_scale"], soft_drift=1)
    )
    await svc.report_drift(session, shop_id=shop.id, report=same, now=NOW)
    row = await _row(session, shop.id, "shopee", "traffic_overview")
    assert (row.drift_state, row.soft_drift_count) == ("drift", 1)


async def test_the_connector_still_cannot_report_a_tiktok_api_dataset(session):
    _, shop = await make_tenant(session)
    report = DriftReport.model_validate(
        _report(platform="tiktok", dataset="orders", source_version=ORDERS_VERSION)
    )
    with pytest.raises(LookupError) as excinfo:
        await svc.report_drift(session, shop_id=shop.id, report=report, now=NOW)
    assert excinfo.type is LookupError


# -- one dataset list: mapping.API_DATASETS ---------------------------------------------------


def test_the_tiktok_api_datasets_sit_beside_the_gateway_datasets_and_never_in_them():
    # the analytics stage is watched too (batch 7, b6-gap-drift-unwatched), soft only
    polled = {("tiktok", s.resource_attr) for s in orchestrate._CLIENT_SHOP_A_POLL_STEPS} | {
        ("tiktok", "analytics")
    }
    assert mapping.API_DATASETS <= polled
    assert not mapping.API_DATASETS & set(mapping.DATASETS)
    assert all(mapping.dataset_spec(p, d) is None for p, d in mapping.API_DATASETS)
    # listed == watched: a dataset is listed only when its answer has field expectations
    tagged = {e.dataset for e in sx.EXPECTATIONS if e.dataset is not None}
    assert {("tiktok", d) for d in tagged} == mapping.API_DATASETS
    assert {("tiktok", "returns"), ("tiktok", "inventory"), ("tiktok", "analytics")} <= (
        mapping.API_DATASETS
    )


async def test_dataset_status_output_is_unchanged_for_both_platforms(session):
    _, tiktok = await make_tenant(session)
    _, shopee = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await svc.report_drift(
        session,
        shop_id=tiktok.id,
        report=DriftReport(
            platform="tiktok",
            dataset="orders",
            state="drift",
            source_version=ORDERS_VERSION,
            missing=["orders[].id"],
        ),
        now=NOW,
        source=DRIFT_SOURCE_API,
    )
    # no "never received" TikTok entries for the seller's Connector page or the popup
    assert await svc.dataset_status(session, shop_id=tiktok.id, platform="tiktok") == []
    shopee_names = [
        s["dataset"]
        for s in await svc.dataset_status(session, shop_id=shopee.id, platform="shopee")
    ]
    assert shopee_names == sorted(d for p, d in mapping.DATASETS if p == "shopee")


# -- B6-11b: TikTok hard vs soft, from the expectations ----------------------------------------


def _orders_page(**order_over: Any) -> dict[str, Any]:
    order: dict[str, Any] = {
        "id": "5770000000000000001",
        "user_id": "u1",
        "status": "COMPLETED",
        "update_time": 1_765_000_000,
        "payment": {"currency": "VND", "sub_total": "100000", "total_amount": "100000"},
        "line_items": [
            {
                "sku_id": "s1",
                "product_id": "p1",
                "sale_price": "100000",
                "platform_discount": "0",
                "seller_discount": "0",
            }
        ],
    }
    order.update(order_over)
    return {"orders": [{k: v for k, v in order.items() if v is not None}]}


def test_required_fields_are_expected_fields_and_only_dataset_endpoints_have_them():
    for e in sx.EXPECTATIONS:
        assert e.required <= e.expected, e.endpoint
        assert not e.required or e.dataset is not None, e.endpoint
    assert {e.dataset for e in sx.EXPECTATIONS if e.required} == {
        "orders",
        "products",
        "returns",
        "inventory",
    }  # analytics is watched, never stopped


def test_a_missing_required_field_is_hard_and_carries_the_api_version():
    check = sx.check_response_drift("POST", ORDER_SEARCH_PATH, _orders_page(id=None))
    assert check is not None and check.hard and not check.soft
    assert check.dataset == "orders" and check.source_version == ORDERS_VERSION
    assert check.hard_missing == ("orders[].id",)


def test_a_missing_optional_field_or_an_unexpected_one_is_soft():
    optional = sx.check_response_drift("POST", ORDER_SEARCH_PATH, _orders_page(user_id=None))
    assert optional is not None and optional.soft and not optional.hard
    added = sx.check_response_drift("POST", ORDER_SEARCH_PATH, _orders_page(brand_new_field=1))
    assert added is not None and added.soft and added.unexpected == ("orders[].brand_new_field",)
    assert sx.check_response_drift("POST", ORDER_SEARCH_PATH, _orders_page()) is None
    # an empty page proves nothing
    assert sx.check_response_drift("POST", ORDER_SEARCH_PATH, {"orders": []}) is None


def test_without_a_watch_a_hard_drift_only_logs_as_before(caplog):
    check = sx.check_response_drift("POST", ORDER_SEARCH_PATH, _orders_page(id=None))
    sx.stop_on_hard_drift(check)  # no active watch: never raises
    drift = [r for r in caplog.records if r.message == "api_schema_drift"]
    assert len(drift) == 1


def test_a_watch_stops_only_its_own_dataset():
    orders = sx.DriftWatch("orders")
    with sx.watching_drift(orders):
        with pytest.raises(sx.TikTokDatasetDriftError) as exc:
            sx.stop_on_hard_drift(
                sx.check_response_drift("POST", ORDER_SEARCH_PATH, _orders_page(id=None))
            )
    assert exc.value.check.dataset == "orders"
    assert orders.hard is not None and orders.responses == 1
    products = sx.DriftWatch("products")
    with sx.watching_drift(products):
        sx.stop_on_hard_drift(
            sx.check_response_drift("POST", ORDER_SEARCH_PATH, _orders_page(id=None))
        )
    assert products.hard is None and products.responses == 0


class _Response:
    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return {"code": 0, "message": "Success", "request_id": "r", "data": self._data}


class _Session:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    def post(self, *a: Any, **k: Any) -> _Response:
        return _Response(self.data)

    get = post


def _client(data: dict[str, Any]) -> tiktok_client.TikTokClient:
    c = tiktok_client.TikTokClient(
        app_key="k", app_secret="s", access_token="t", base_url="https://x", shop_cipher="c"
    )
    c._session = cast(requests.Session, _Session(data))
    return c


def test_the_client_raises_the_stop_only_inside_a_watch_for_that_dataset():
    c = _client(_orders_page(id=None))
    # unwatched: unchanged behaviour, the page comes back as sent
    assert len(c.post(ORDER_SEARCH_PATH, body={})["orders"]) == 1
    with sx.watching_drift(sx.DriftWatch("orders")):
        with pytest.raises(sx.TikTokDatasetDriftError) as excinfo:
            c.post(ORDER_SEARCH_PATH, body={})
    assert excinfo.type is sx.TikTokDatasetDriftError


# -- B6-11b: the stop inside the TikTok sync ---------------------------------------------------


def _orders_step(data: dict[str, Any], handed: list[Any]):
    c = _client(data)

    async def sync_orders(*, resource, shop_id, handoff_fn, **_: Any) -> SyncOutcome:
        page = c.post(ORDER_SEARCH_PATH, body={})
        for order in page["orders"]:
            await handoff_fn("tiktok.orders.raw", shop_id, order)
        return SyncOutcome(
            resource="orders", shop_id=shop_id, fetched=len(page["orders"]), persisted=1
        )

    return orchestrate._PollStep(ORDER_SEARCH_PATH, "orders", sync_orders)


async def _poll_orders(session, shop, data, handed):
    async def handoff(channel, key, value):
        handed.append(value)

    return await orchestrate._run_poll_step(
        _orders_step(data, handed),
        resources=type("R", (), {"orders": object()})(),
        rate_limiter=type("L", (), {"is_exhausted": lambda *a, **k: False})(),
        handoff_fn=handoff,
        app_id="app",
        shop_key="tt",
        sync_state={},
        sleep=lambda _s: None,
        deadline=orchestrate._CycleDeadline(budget_seconds=60),
        drift_target=orchestrate.DriftTarget(session=session, shop_id=shop.id),
    )


async def test_a_tiktok_hard_drift_stops_the_dataset_and_writes_the_shared_row(session):
    _, shop = await make_tenant(session)
    handed: list[Any] = []
    outcome = await _poll_orders(session, shop, _orders_page(id=None), handed)
    assert handed == []  # zero rows, like a Shopee hard drift
    assert outcome.skipped and outcome.error is None and outcome.persisted == 0
    assert not orchestrate._step_failed_the_cycle(outcome)  # a stop, not a broken cycle
    row = await _row(session, shop.id, "tiktok", "orders")
    assert (row.drift_state, row.drift_source_version) == ("drift", ORDERS_VERSION)
    assert row.drift_detail["missing"] == ["orders[].id"]
    assert row.drift_detail["endpoint"] == f"POST {ORDER_SEARCH_PATH}"

    # a clean read of the same version clears it, like an ``ok`` report
    outcome = await _poll_orders(session, shop, _orders_page(), handed)
    assert len(handed) == 1 and not outcome.skipped
    row = await _row(session, shop.id, "tiktok", "orders")
    assert (row.drift_state, row.drift_detail, row.drift_source_version) == ("ok", None, None)


async def test_an_older_api_version_never_clears_a_newer_versions_flag(session):
    _, shop = await make_tenant(session)
    await svc.report_drift(
        session,
        shop_id=shop.id,
        report=DriftReport(
            platform="tiktok",
            dataset="orders",
            state="drift",
            source_version="209912",
            missing=["orders[].id"],
        ),
        now=NOW,
        source=DRIFT_SOURCE_API,
    )
    await _poll_orders(session, shop, _orders_page(), [])
    row = await _row(session, shop.id, "tiktok", "orders")
    assert (row.drift_state, row.drift_source_version) == ("drift", "209912")
    # and a newer version's clean read clears an older version's flag
    await svc.report_drift(
        session,
        shop_id=shop.id,
        report=DriftReport(
            platform="tiktok",
            dataset="products",
            state="drift",
            source_version="202001",
            missing=["products[].id"],
        ),
        now=NOW,
        source=DRIFT_SOURCE_API,
    )
    await svc.report_drift(
        session,
        shop_id=shop.id,
        report=DriftReport(
            platform="tiktok", dataset="products", state="ok", source_version=ORDERS_VERSION
        ),
        now=NOW,
        source=DRIFT_SOURCE_API,
    )
    row = await _row(session, shop.id, "tiktok", "products")
    assert (row.drift_state, row.drift_source_version) == ("ok", None)


async def test_a_tiktok_soft_drift_is_counted_once_per_read_and_never_stops(session):
    _, shop = await make_tenant(session)
    handed: list[Any] = []
    for _ in range(2):
        outcome = await _poll_orders(session, shop, _orders_page(brand_new_field=1), handed)
        assert not outcome.skipped
    assert len(handed) == 2
    row = await _row(session, shop.id, "tiktok", "orders")
    assert (row.drift_state, row.soft_drift_count) == ("ok", 2)
    assert row.soft_drift_at is not None and row.drift_detail is None
    # a clean read counts 0 more and does not clear the count
    await _poll_orders(session, shop, _orders_page(), handed)
    assert (await _row(session, shop.id, "tiktok", "orders")).soft_drift_count == 2


async def test_a_step_that_read_nothing_never_clears_a_flag(session):
    _, shop = await make_tenant(session)
    await _poll_orders(session, shop, _orders_page(id=None), [])

    async def rate_limited(*, shop_id, **_: Any) -> SyncOutcome:
        return SyncOutcome(resource="orders", shop_id=shop_id, skipped=True)

    await orchestrate._run_poll_step(
        orchestrate._PollStep(ORDER_SEARCH_PATH, "orders", rate_limited),
        resources=type("R", (), {"orders": object()})(),
        rate_limiter=type("L", (), {"is_exhausted": lambda *a, **k: False})(),
        handoff_fn=None,
        app_id="app",
        shop_key="tt",
        sync_state={},
        sleep=lambda _s: None,
        deadline=orchestrate._CycleDeadline(budget_seconds=60),
        drift_target=orchestrate.DriftTarget(session=session, shop_id=shop.id),
    )
    assert (await _row(session, shop.id, "tiktok", "orders")).drift_state == "drift"


async def test_a_step_that_stops_partway_on_an_api_error_never_clears_a_flag(session):
    _, shop = await make_tenant(session)
    await _poll_orders(session, shop, _orders_page(id=None), [])
    c = _client(_orders_page())

    async def clean_page_then_api_error(*, shop_id, **_: Any) -> SyncOutcome:
        c.post(ORDER_SEARCH_PATH, body={})  # page 1 is clean, then pagination fails
        return SyncOutcome(resource="orders", shop_id=shop_id, fetched=1, error="TikTokAPIError")

    outcome = await orchestrate._run_poll_step(
        orchestrate._PollStep(ORDER_SEARCH_PATH, "orders", clean_page_then_api_error),
        resources=type("R", (), {"orders": object()})(),
        rate_limiter=type("L", (), {"is_exhausted": lambda *a, **k: False})(),
        handoff_fn=None,
        app_id="app",
        shop_key="tt",
        sync_state={},
        sleep=lambda _s: None,
        deadline=orchestrate._CycleDeadline(budget_seconds=60),
        drift_target=orchestrate.DriftTarget(session=session, shop_id=shop.id),
    )
    assert outcome.error is not None
    row = await _row(session, shop.id, "tiktok", "orders")
    assert (row.drift_state, row.drift_source_version) == ("drift", ORDERS_VERSION)


def test_both_real_callers_pass_the_drift_target():
    from juli_backend.workers.services.polling import ingestion

    for module in (orchestrate, ingestion):
        src = Path(module.__file__).read_text("utf-8")
        calls = src.split("await _run_poll_step(")[1:]
        assert len(calls) > 0, module.__name__
        missing = [c for c in calls if "drift_target=" not in c.split("\n            )")[0]]
        assert missing == [], module.__name__


def test_the_step_paths_carry_an_api_version():
    for path in (ORDER_SEARCH_PATH, PRODUCT_SEARCH_PATH, INVENTORY_SEARCH_PATH):
        assert sx.api_version(path) is not None and sx.api_version(path).isdigit()


# -- migration 146 (static; the Postgres up/down is the integration test) ---------------------


def _module():
    spec = importlib.util.spec_from_file_location("m146", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_146_fits_alembic_chains_on_143_and_the_tree_keeps_one_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module()
    assert mig.revision == "146_b1206_ingest_soft_drift" and len(mig.revision) <= 32
    assert mig.down_revision == "143_order_status_nullable"
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {r.revision for r in script.walk_revisions()}


def test_146_is_literal_additive_sql():
    import sys

    sys.path.insert(0, str(REPO / "infra/scripts"))
    from migration_additive_gate import evaluate_migration_paths

    result = evaluate_migration_paths([MIGRATION])
    assert [f.render() for f in result.findings] == [] and result.accepted
    src = MIGRATION.read_text("utf-8")
    assert 'f"' not in src and "f'" not in src
    up = src.split("def upgrade")[1].split("\ndef ")[0]
    assert "ADD COLUMN soft_drift_count integer" in up
    assert "ADD COLUMN soft_drift_at timestamp" in up
    assert "NOT NULL" not in up and "DEFAULT" not in up.upper().replace("DEFAULT_", "")
