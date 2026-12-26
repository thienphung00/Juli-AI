"""The affiliate entity answers only its own figures, at the scope asked (w4-r4 t2, D677).

- orders, GMV, AOV and commission are the entity's figures; a product question reads that
  product's affiliate lines (`product_affiliate_from_lines`), never the shop's figure;
- a % or profit metric that names the affiliate is the registry's metric: it is evaluated over
  gold (`read_metric`) when the registry has it at that scope, else no figure. Never the
  commission amount under its label.

On the bank's sample world (02/10-05/10): gold carries the shop's commission, the affiliate lines
are empty. Fixture numbers only."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from juli_backend.services.analytics_agent import metric_tools
from tests.unit.analytics_agent.bank import combos, runner
from tests.unit.analytics_agent.bank.sqlite_data import SqliteServiceData
from tests.unit.analytics_agent.bank.world import build_sqlite, sqlite_factory

A, B = date(2026, 10, 2), date(2026, 10, 5)  # dimensions `explicit_range`
ITEM = "1002"  # dimensions `product_id`
SCOPES = {"shop": "shop", "product": "product_id"}
NO_FIGURE = {"needs_choice", "data_missing", "not_applicable", "unsupported"}


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    path = tmp_path_factory.mktemp("affiliate_scope") / "shop.sqlite"
    return path, build_sqlite(path)


async def _ask(world: tuple[Path, Any], metric: str, scope: str) -> tuple[Any, list, list]:
    path, shop_id = world
    case = combos.data_case("explicit_range", SCOPES[scope], metric, "value")
    calls: list[tuple[Any, ...]] = []
    async with sqlite_factory(path) as factory:
        data = SqliteServiceData(factory, shop_id)
        real = data.entity_totals

        async def spy(kind: str, a: date, b: date, item: str | None = None) -> dict[str, Any]:
            calls.append((kind, a, b, item))
            return await real(kind, a, b, item)

        with patch.object(data, "entity_totals", spy):
            out = await runner.ask(factory, data, shop_id, case)
    answers = [a for a in out.of("data_answer") if a.get("kind") == "metric_total"]
    return out, answers, calls


async def _registry(world: tuple[Path, Any], metric: str, scope: str) -> dict[str, Any]:
    path, shop_id = world
    args = {"metric": metric, "scope": scope, "start": str(A), "end": str(B)}
    if scope == "product":
        args["item_id"] = ITEM
    async with sqlite_factory(path) as factory:
        data = SqliteServiceData(factory, shop_id)
        return await metric_tools.run_tool(metric_tools.DataPortReader(data), args, B)


async def _shop_commission(world: tuple[Path, Any]) -> float:
    got = await _registry(world, "cost_affiliate", "shop")
    assert got.get("value") is not None, got
    return float(got["value"])


async def test_product_commission_stays_at_product_scope(world: tuple[Path, Any]) -> None:
    out, answers, calls = await _ask(world, "cost_affiliate", "product")
    shop = await _shop_commission(world)
    assert calls, "the affiliate entity was not asked"
    assert all(c[3] == ITEM for c in calls), calls  # the product's lines, never the shop read
    assert all(float(a.get("value_raw") or 0) != shop for a in answers), answers
    # the bank world's affiliate lines are empty: the product has no commission figure
    assert set(out.stop_reasons) <= NO_FIGURE and not answers, out.stop_reasons


async def test_shop_commission_pct_is_the_registry_metric(world: tuple[Path, Any]) -> None:
    out, answers, _ = await _ask(world, "cost_affiliate_pct", "shop")
    want = await _registry(world, "cost_affiliate_pct", "shop")
    shop = await _shop_commission(world)
    assert want.get("value") is not None, want
    assert out.stop_reasons == ["data_answer"] and len(answers) == 1, out.stop_reasons
    assert float(answers[0]["value_raw"]) != shop
    assert float(answers[0]["value_raw"]) == pytest.approx(float(want["value"]))
    assert "Hoa hồng Tiếp thị liên kết" != answers[0]["title_vi"].split(" (")[0]


@pytest.mark.parametrize(
    ("metric", "scope"),
    [
        ("cost_affiliate_pct", "product"),
        ("channel_cost_pct_affiliate", "shop"),
        ("channel_profit_before_discount_affiliate", "shop"),
        ("kol_commission", "shop"),
    ],
)
async def test_metric_the_registry_cannot_read_has_no_figure(
    metric: str, scope: str, world: tuple[Path, Any]
) -> None:
    got = await _registry(world, metric, scope)
    assert got.get("no_data") is True, got  # the registry has no figure here
    out, answers, _ = await _ask(world, metric, scope)
    assert set(out.stop_reasons) <= NO_FIGURE and not answers, (
        f"{metric}/{scope}: {out.stop_reasons} {[a.get('value') for a in answers]}"
    )
