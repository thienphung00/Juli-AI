"""R1 follow-ups (batch-1217 t5): cancelled strings read facts.order_status, no number changes."""

from __future__ import annotations

import ast
import asyncio
import inspect
import uuid
from datetime import date
from decimal import Decimal
from types import ModuleType
from typing import Any

import pandas as pd
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from juli_backend.ai.features import anomaly
from juli_backend.domains.stock_alert.services import data as stock_data
from juli_backend.facts.order_status import OrderStatus


def _string_constants(module: ModuleType) -> set[str]:
    tree = ast.parse(inspect.getsource(module))
    return {
        n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }


def test_stock_alert_cancelled_is_the_fact_status() -> None:
    assert stock_data.CANCELLED is OrderStatus.CANCELLED


def test_anomaly_has_no_private_cancelled_literal() -> None:
    assert "cancelled" not in _string_constants(anomaly)


def test_anomaly_seller_fault_cancel_rate_numbers_pinned() -> None:
    ref = pd.Timestamp("2026-01-31", tz="UTC")
    orders = pd.DataFrame(
        {
            "shop_id": ["a", "a", "a", "a", "b"],
            "created_at": pd.to_datetime(["2026-01-30"] * 5, utc=True),
            "status": ["cancelled", "cancelled", "delivered", "delivered", "cancelled"],
            "is_seller_fault": [True, False, False, False, None],
        }
    )
    got = anomaly._compute_seller_fault_cancel_rate_30d(orders, ref)
    rates = dict(zip(got["shop_id"], got["seller_fault_cancel_rate_30d"], strict=True))
    assert rates["a"] == 0.25
    assert pd.isna(rates["b"])


# -- R1-calendar-refresh-wiring (A7): each run awaits facts.calendar.refresh exactly once ------


class _Stop(Exception):
    """Ends a caller's run right after it asked the calendar."""


@pytest.fixture
def refresh_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    from juli_backend.facts import calendar

    calendar.reset()
    calls: list[dict[str, Any]] = []

    async def _refresh(_session: Any, *, force: bool = False, **_k: Any) -> Any:
        calls.append({"force": force})
        return calendar.current()

    monkeypatch.setattr(calendar, "refresh", _refresh)
    yield calls
    calendar.reset()


class _Sink:
    async def emit(self, _event: dict[str, Any]) -> None:
        return None


async def _factory() -> tuple[Any, Any]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def test_chat_ask_awaits_refresh_once(
    monkeypatch: pytest.MonkeyPatch, refresh_calls: list[dict[str, Any]]
) -> None:
    from juli_backend.services.analytics_agent import engine as chat
    from juli_backend.services.analytics_agent.types import AskRequest

    async def _run(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(chat, "_run", _run)

    async def scenario() -> None:
        engine, factory = await _factory()
        try:
            await chat.run(
                AskRequest(shop_id=uuid.uuid4(), platform="shopee", template="weekly"),
                read_session_factory=factory,
                llm=object(),
                jev=object(),
                sink=_Sink(),
                labels=object(),
            )
        finally:
            await engine.dispose()

    asyncio.run(scenario())
    assert len(refresh_calls) == 1


def test_diagnosis_report_awaits_refresh_once_per_run(
    monkeypatch: pytest.MonkeyPatch, refresh_calls: list[dict[str, Any]]
) -> None:
    from juli_backend.services.shop_diagnosis_daily import job

    async def _plan(*_a: Any, **_k: Any) -> Any:
        class _P:
            end = date(2026, 3, 31)
            config = None
            shop_key = "k"

        return _P()

    def _fetch_and_build(*_a: Any, **_k: Any) -> Any:
        raise _Stop

    monkeypatch.setattr(job, "_plan", _plan)
    monkeypatch.setattr(job, "_fetch_and_build", _fetch_and_build)

    async def scenario() -> None:
        engine, factory = await _factory()
        try:
            with pytest.raises(_Stop):
                await job.build_and_store_shop_diagnosis(
                    session_factory=factory,
                    shop_id=uuid.uuid4(),
                    app_key="k",
                    app_secret="s",
                    create_resources=lambda _config: object(),
                )
        finally:
            await engine.dispose()

    asyncio.run(scenario())
    assert refresh_calls == [{"force": True}]


def test_stock_alert_job_awaits_refresh_once_for_all_shops(
    monkeypatch: pytest.MonkeyPatch, refresh_calls: list[dict[str, Any]]
) -> None:
    from juli_backend.domains.stock_alert.services import job
    from juli_backend.services.ops import overview

    class _Listing:
        platform = "shopee"

        def __init__(self) -> None:
            self.shop_id = uuid.uuid4()

    async def _shops(_session: Any) -> list[Any]:
        return [_Listing(), _Listing()]

    async def _run_shop(*_a: Any, **_k: Any) -> Any:
        raise _Stop

    monkeypatch.setattr(overview, "list_shops", _shops)
    monkeypatch.setattr(job, "run_shop", _run_shop)

    async def scenario() -> Any:
        engine, factory = await _factory()
        try:
            return await job.run_all(factory)
        finally:
            await engine.dispose()

    summary = asyncio.run(scenario())
    assert (summary.shops, summary.failed) == (2, 2)
    assert refresh_calls == [{"force": True}]  # one read for the run, not one per shop


# -- R1-double-day-copy-kpi (A8): expected_move reads the facts calendar ----------------------


def _old_all_double_days(first: date, last: date, pad: int = 1) -> frozenset[date]:
    """The copy that lived in expected_move before R1 (pinned as the old values)."""
    from datetime import timedelta

    out: set[date] = set()
    for year in range(first.year, last.year + 1):
        for month in range(1, 13):
            centre = date(year, month, month)
            out |= {centre + timedelta(k) for k in range(-pad, pad + 1)}
    return frozenset(out)


@pytest.mark.parametrize("pad", [0, 1, 2])
@pytest.mark.parametrize(
    ("first", "last"),
    [
        (date(2024, 2, 29), date(2024, 3, 3)),
        (date(2025, 12, 20), date(2026, 1, 5)),
        (date(2023, 1, 1), date(2027, 12, 31)),
    ],
)
def test_all_double_days_values_unchanged(first: date, last: date, pad: int) -> None:
    from juli_backend.services.shopee_kpi import expected_move

    assert expected_move.all_double_days(first, last, pad) == _old_all_double_days(first, last, pad)


def test_all_double_days_has_no_private_double_day_rule() -> None:
    from juli_backend.services.shopee_kpi import expected_move

    src = inspect.getsource(expected_move.all_double_days)
    assert "date(year, month, month)" not in src
    assert "calendar" in src


# -- CL-S1-dead-code (A10): modules with no importer in backend/src are gone -------------------


@pytest.mark.parametrize("name", ["analytics_kpi_masking", "seeds"])
def test_dead_service_dirs_are_deleted(name: str) -> None:
    from pathlib import Path

    import juli_backend

    assert not (Path(juli_backend.__file__).parent / "services" / name).exists()


def test_adr038_alias_values_are_pinned() -> None:
    """The alias key lost its twin with the deleted masker (CL-S1); these values stay."""
    from juli_backend.core.privacy.deidentify import _stable_alias

    assert _stable_alias("buyer", "7493") == "demo-buyer-adcd4555"
    assert _stable_alias("product", "x") == "demo-product-74c0c18e"


# -- R1-coercion-copies-outside (A4): keep-None copies point at core.money ---------------------


def test_keyword_metrics_decimal_is_core_opt_decimal() -> None:
    from juli_backend.core.money import opt_decimal
    from juli_backend.domains.market_forecast.services.keywords import metrics

    assert metrics._decimal is opt_decimal
    assert metrics._decimal(None) is None
    assert metrics._decimal(0.1) == Decimal("0.1")
    assert metrics._decimal(0) == Decimal("0")


def test_promotion_from_json_reads_none_and_numbers_like_before() -> None:
    from juli_backend.services.lever_flows.promotion import PromotionProposal

    got = PromotionProposal.from_json(
        {"lever": "x", "ok": True, "price": 1000.5, "cost": None, "new_price": 900}
    )
    assert got is not None
    assert got.price == Decimal("1000.5")
    assert got.cost is None
    assert got.new_price == Decimal("900")


def test_promotion_has_no_private_keep_none_coercion() -> None:
    from juli_backend.services.lever_flows import promotion

    assert "Decimal(str(" not in inspect.getsource(promotion.PromotionProposal.from_json)


# -- Q167 follow-up: the sample catalogue seeds the SINGLE item's cost for a pack name -----------

#: (name, cost) of every sample variation before Q167, the numbers a reload wrote (pinned for the
#: variations whose name states no pack: they must not move).
_NO_PACK_COSTS = {
    "500ml hương chanh": 27_000,
    "500ml hương trà xanh": 27_000,
    "Size M 45x55cm": 19_500,
    "Size L 55x65cm": 23_500,
    "Hộp 640ml": 84_500,
    "Hộp 1040ml": 109_500,
}


def test_sample_pack_names_carry_the_single_items_cost() -> None:
    from juli_backend.core.pack_text import pack_count_of_line_name
    from juli_backend.services.sample_shop.catalog import PRODUCTS

    packs = 0
    for product in PRODUCTS:
        for v in product.variations:
            n = pack_count_of_line_name(v.name)
            if n and n > 1:
                packs += 1
                assert v.cost * n <= v.price, (v.name, v.cost, n, v.price)
    assert packs >= 3  # Combo 3 chai, Bộ 5 khăn x2, Bộ 3 hộp


def test_sample_variations_without_a_pack_keep_their_cost() -> None:
    from juli_backend.services.sample_shop.catalog import PRODUCTS

    got = {v.name: v.cost for p in PRODUCTS for v in p.variations}
    for name, cost in _NO_PACK_COSTS.items():
        assert got[name] == cost, name
    assert got["Combo 3 chai"] == 27_000  # the single bottle, as before


def test_sample_pack_cost_times_pack_is_the_old_whole_set_cost() -> None:
    """After the nightly reload (a changed value appends a new sku_cost version,
    test_shop_inputs.py::test_the_projection_always_equals_the_latest_version) the profit engine
    prices a "Bộ N" line at cost x N = the whole set's old seed, so the sample shop's profit
    returns to its pre-Q167 figure (Bộ 3 hộp exactly, Bộ 5 khăn within one 500 step)."""
    from juli_backend.core.pack_text import pack_count_of_line_name
    from juli_backend.services.sample_shop.catalog import PRODUCTS

    for product in PRODUCTS:
        for v in product.variations:
            n = pack_count_of_line_name(v.name) or 1
            if n > 1:
                old_whole_set = {"Bộ 3 hộp": 229_500, "Bộ 5 khăn xám": 35_500}.get(v.name)
                if old_whole_set is not None:
                    assert abs(v.cost * n - old_whole_set) <= 500, v.name


def test_ingest_readers_number_is_core_opt_decimal() -> None:
    from juli_backend.core.money import opt_decimal
    from juli_backend.services.ingest import readers

    assert readers._number is opt_decimal
    assert readers._number(None) is None
    assert readers._number(12.5) == Decimal("12.5")
    assert readers._number("7") == Decimal("7")
