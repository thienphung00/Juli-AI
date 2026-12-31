"""ETL-B5 t1 (spec G-1217 v3 §6.4, §8 G-ONE-CALC, §10 A1): every reader takes its bottleneck from
the stored signals (``bottleneck_signals``), never a picker of its own.

- the repository reads the newest judged end day of (shop, window) and the signal rows of one end
  day in the engine's rank order, optionally one level / item;
- the read service returns state, window, end day, stale and the ranked signals; the window is the
  shop's Settings ``engine_window`` (default 7); no marker = "not judged", empty, nothing
  recomputed;
- A1 cross-screen: the same shop, window and end day give the same top signal (level, item,
  metric) on TikTok Phân tích (``/v1/demo/analysis``), Shopee Phân tích (``/metric-view``), the
  builder's products (``/channel-split/products`` ``weakest_metric``) and the export's critical
  items; and every screen shows "not judged" when there is no marker;
- the Ops twins answer the seller's block;
- the signals are read outside the read cache: new rows show on the next request.
Synthetic shops and figures only (the ``session`` fixture is SQLite; the Postgres / RLS half is
``tests/integration/test_b5_signal_reads_db.py``).
"""

from __future__ import annotations

import ast
import uuid
from datetime import date, datetime
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from juli_backend.models.bottleneck_signals import JUDGED_METRIC
from juli_backend.repositories.bottleneck_signals import BottleneckSignalsRepo
from juli_backend.repositories.shop_diagnosis import ShopDiagnosisReportsRepo
from juli_backend.services import bottleneck_signals as signals_read
from juli_backend.services.ops.staff import StaffMember
from juli_backend.services.shop_rules import rules as shop_rules
from tests.support.api import authenticate, build_app, client_for
from tests.support.shopee_analytics import CUR_END, seed_shopee_shop

END = date(2026, 10, 6)
OLDER = date(2026, 10, 5)
PARAMS = {"period": "7d", "as_of": CUR_END.isoformat()}
DEMO = "/v1/demo/shopee"


def _row(level: str, item: str, metric: str, rank: int, **kw: Any) -> dict[str, Any]:
    return {
        "platform": "shopee",
        "level": level,
        "item_id": item,
        "metric": metric,
        "status": "signal",
        "skip_reason": None,
        "rank": rank,
        "kind": kw.get("kind", "funnel"),
        "path": "critical",
        "current": D(kw.get("current", "0.02")),
        "reference": D(kw.get("reference", "0.05")),
        "drop_pct": 0.6,
        "delta_gmv": D(kw.get("delta_gmv", "700000.00")),
        "delta_profit": D(kw.get("delta_profit", "70000.00")),
        "strategies": [{"name": "s", "level": "P", "write": "W", "trade_off": []}],
        "hidden_strategies": [],
        "notes": [],
        "engine_version": "test",
        "stale": False,
    }


def _skipped(level: str, item: str, metric: str) -> dict[str, Any]:
    return {
        "platform": "shopee", "level": level, "item_id": item, "metric": metric,
        "status": "skipped", "skip_reason": "insufficient_history", "engine_version": "test",
        "stale": False,
    }  # fmt: skip


def _marker() -> dict[str, Any]:
    return {
        "platform": "shopee", "level": "shop", "item_id": "", "metric": JUDGED_METRIC,
        "status": "judged", "skip_reason": None, "engine_version": "test", "stale": False,
    }  # fmt: skip


#: the newest judged end day: product 1002's CTR first, then the shop's views, then 1001's AOV
NEWEST = [
    _row("product", "1002", "ctr", 1, delta_gmv="900000.00"),
    _row("shop", "", "views", 2, current="1000", reference="2000", delta_gmv="500000.00"),
    _row("product", "1001", "aov", 3, current="90000", reference="120000"),
    _row("product", "1001", "margin", 4, kind="cost"),
    _skipped("product", "1003", "ctor"),
    _marker(),
]


async def _seed(session, shop_id) -> None:
    repo = BottleneckSignalsRepo(session)
    # an older end day with another top signal: never read while a newer one is judged
    await repo.replace(shop_id, 7, OLDER, [_row("product", "1001", "views", 1), _marker()])
    await repo.replace(shop_id, 7, END, NEWEST)
    # a newer end day WITHOUT a marker (the step did not finish): not judged, not read
    await repo.replace(shop_id, 7, date(2026, 10, 7), [_row("shop", "", "aov", 1)])
    # the 30-day window: its own rows
    await repo.replace(shop_id, 30, END, [_row("product", "1003", "ctor", 1), _marker()])
    await session.flush()


async def switch_on(session, shop_id) -> None:
    """D853: the shop's ``bottleneck_engine`` switch, which gates the signals read on every
    screen. Only the Ops route sets it in production (``test_b5_d853_engine_switch.py``)."""
    operator = StaffMember(
        id=uuid.uuid4(), email="operator@example.com", role="operator", active=True, user_id=None
    )
    await shop_rules.set_bottleneck_engine(session, shop_id, on=True, by=operator, user_id=None)
    await session.commit()


@pytest.fixture
async def seeded(session):
    """A switched-on shop (D690): its screens read the signals table."""
    shop = await seed_shopee_shop(session, rules=True)
    await session.commit()
    await switch_on(session, shop.shop_id)
    return shop


# -- repository ---------------------------------------------------------------------------------


async def test_the_repo_reads_the_newest_judged_end_day_and_its_signals_by_rank(session, seeded):
    await _seed(session, seeded.shop_id)
    repo = BottleneckSignalsRepo(session)
    marker = await repo.latest_judged(seeded.shop_id, 7)
    assert marker is not None and marker.end_day == END and marker.stale is False
    rows = await repo.signals(seeded.shop_id, 7, END)
    assert [(r.level, r.item_id, r.metric) for r in rows] == [
        ("product", "1002", "ctr"),
        ("shop", "", "views"),
        ("product", "1001", "aov"),
        ("product", "1001", "margin"),
    ]
    only = await repo.signals(seeded.shop_id, 7, END, level="product", item_id="1001")
    assert [r.metric for r in only] == ["aov", "margin"]
    assert await repo.latest_judged(seeded.shop_id, 90) is None


# -- read service ------------------------------------------------------------------------------


async def test_the_service_returns_the_ranked_signals_of_the_settings_window(session, seeded):
    await _seed(session, seeded.shop_id)
    read = await signals_read.read_signals(session, seeded.shop_id)
    assert (read.state, read.window_days, read.end_day, read.stale) == ("judged", 7, END, False)
    top = read.signals[0]
    assert (top.level, top.item_id, top.metric, top.rank) == ("product", "1002", "ctr", 1)
    assert top.current == pytest.approx(0.02) and top.reference == pytest.approx(0.05)
    assert top.delta_gmv == pytest.approx(900_000) and top.delta_profit == pytest.approx(70_000)
    assert top.strategies == [{"name": "s", "level": "P", "write": "W", "trade_off": []}]
    shop_level = read.signals[1]
    assert shop_level.item_id is None  # the shop level names no item
    block = read.as_json()
    assert block["state"] == "judged" and block["end_day"] == END.isoformat()
    assert [s["metric"] for s in block["signals"]] == ["ctr", "views", "aov", "margin"]
    assert block["signals"][0]["delta_gmv"] == 900_000.0  # JSON numbers, never Decimal strings

    await shop_rules.set_rule(
        session, seeded.shop_id, rule_key="engine_window", scope_ref=None, value=30,
        set_by="seller", set_by_user_id=None,
    )  # fmt: skip
    read30 = await signals_read.read_signals(session, seeded.shop_id)
    assert read30.window_days == 30
    assert [(s.item_id, s.metric) for s in read30.signals] == [("1003", "ctor")]


async def test_one_item_and_the_weakest_funnel_metric_per_product(session, seeded):
    await _seed(session, seeded.shop_id)
    read = await signals_read.read_signals(session, seeded.shop_id, item_id="1001")
    assert [s.metric for s in read.signals] == ["aov", "margin"]
    full = await signals_read.read_signals(session, seeded.shop_id)
    # the product's first FUNNEL signal (a cost metric is not a funnel step)
    assert full.weakest_metric_by_product() == {"1002": "ctr", "1001": "aov"}


async def test_no_marker_is_not_judged_and_nothing_is_recomputed(session, seeded):
    read = await signals_read.read_signals(session, seeded.shop_id)
    assert (read.state, read.end_day, read.stale, read.signals) == ("not_judged", None, None, ())
    assert read.as_json() == {
        "state": "not_judged",
        "window_days": 7,
        "end_day": None,
        "stale": None,
        "signals": [],
    }


# -- A1: the same top signal on every screen ----------------------------------------------------


async def _store_report(session, shop_id) -> None:
    await ShopDiagnosisReportsRepo(session).save(
        shop_id,
        end_date=CUR_END,
        ranking="60d",
        report={"shop_name": "synthetic", "end": CUR_END.isoformat(), "ranking": "60d"},
        built_at=datetime(2026, 10, 8, 1, 0),
    )
    await session.commit()


async def _screens(session, seeded) -> dict[str, Any]:
    from juli_backend.domains.exports.services import collect

    app = build_app(session)
    authenticate(app, user=seeded.user, shop=seeded.shop)
    async with client_for(app) as client:
        analysis = await client.get("/v1/demo/analysis")
        view = await client.get(f"{DEMO}/metric-view", params={**PARAMS, "metric": "gmv"})
        products = await client.get(f"{DEMO}/channel-split/products", params=PARAMS)
    app.dependency_overrides.clear()
    for r in (analysis, view, products):
        assert r.status_code == 200, r.text[:300]
    data = await collect.collect_tong_quan(
        session,
        seeded.shop_id,
        shop_name="Mẫu",
        now=datetime(2026, 10, 8),
        as_of=CUR_END,
        signals_switch=shop_rules.bottleneck_engine_on,
    )
    return {
        "analysis": analysis.json(),
        "view": view.json(),
        "products": products.json(),
        "export": data.analysis,
    }


async def test_a1_every_screen_names_the_same_top_signal(session, seeded):
    await _seed(session, seeded.shop_id)
    await _store_report(session, seeded.shop_id)
    got = await _screens(session, seeded)

    def top(block: dict[str, Any]) -> tuple[str, str | None, str]:
        assert block["state"] == "judged" and block["end_day"] == END.isoformat()
        s = block["signals"][0]
        return s["level"], s["item_id"], s["metric"]

    want = ("product", "1002", "ctr")
    assert top(got["analysis"]["bottleneck"]) == want
    assert top(got["view"]["bottleneck"]) == want
    weakest = {p["product_id"]: p["weakest_metric"] for p in got["products"]["products"]}
    assert weakest["1002"] == "ctr" and weakest["1001"] == "aov"
    assert weakest["1003"] is None  # only a skipped key: no bottleneck named
    assert got["products"]["bottleneck"]["state"] == "judged"
    first = got["export"][0]
    assert (first.scope, first.metric) == ("Sản phẩm", "CTR")
    assert first.target == "Nước rửa chén ClientShopB 500ml"  # product 1002's name
    assert first.at_stake_per_day == pytest.approx(900_000 / 7)
    # the export rows follow the engine's rank, one per signal
    assert [r.metric for r in got["export"]] == ["CTR", "Lượt xem", "AOV", "Biên lợi nhuận"]


async def test_a1_every_screen_shows_not_judged_without_a_marker(session, seeded):
    await _store_report(session, seeded.shop_id)
    got = await _screens(session, seeded)
    assert got["analysis"]["bottleneck"]["state"] == "not_judged"
    assert got["view"]["bottleneck"] == {
        "state": "not_judged", "window_days": 7, "end_day": None, "stale": None, "signals": [],
    }  # fmt: skip
    assert got["products"]["bottleneck"]["state"] == "not_judged"
    assert all(p["weakest_metric"] is None for p in got["products"]["products"])
    assert got["export"] == []


async def test_the_metric_view_of_one_product_carries_that_products_signals(session, seeded):
    await _seed(session, seeded.shop_id)
    app = build_app(session)
    authenticate(app, user=seeded.user, shop=seeded.shop)
    async with client_for(app) as client:
        res = await client.get(
            f"{DEMO}/metric-view", params={**PARAMS, "metric": "aov", "product_id": "1001"}
        )
    app.dependency_overrides.clear()
    assert res.status_code == 200, res.text[:300]
    assert [s["metric"] for s in res.json()["bottleneck"]["signals"]] == ["aov", "margin"]


async def test_new_signals_show_on_the_next_request_past_the_read_cache(
    session, seeded, monkeypatch
):
    """The writer's Core DELETE + INSERT bumps no data_version: the signals must not be cached
    inside the screen body (a cached body is served while the version has not moved)."""
    from juli_backend.services.kpi_cache import read_cache

    store: dict[Any, Any] = {}

    async def cached_read(shop_id, route, params, compute):
        key = (shop_id, route, repr(sorted(params.items())))
        if key not in store:
            store[key] = await compute()
        return store[key]

    monkeypatch.setattr(read_cache, "cached_read", cached_read)
    app = build_app(session)
    authenticate(app, user=seeded.user, shop=seeded.shop)
    async with client_for(app) as client:
        before = await client.get(f"{DEMO}/metric-view", params=PARAMS)
        await _seed(session, seeded.shop_id)
        await session.commit()
        after = await client.get(f"{DEMO}/metric-view", params=PARAMS)
        products = await client.get(f"{DEMO}/channel-split/products", params=PARAMS)
        products_again = await client.get(f"{DEMO}/channel-split/products", params=PARAMS)
    app.dependency_overrides.clear()
    assert before.json()["bottleneck"]["state"] == "not_judged"
    assert after.json()["bottleneck"]["signals"][0]["metric"] == "ctr"
    assert products.json() == products_again.json()


# -- Ops twins ---------------------------------------------------------------------------------


async def test_the_ops_twins_answer_the_sellers_block(session, seeded, monkeypatch):
    from tests.unit.test_ops_shopee_dashboards import _ops_client

    await _seed(session, seeded.shop_id)
    await session.commit()
    app = await _ops_client(session, monkeypatch, "viewer")
    base = f"/v1/ops/shops/{seeded.shop_id}/shopee/analytics"
    async with client_for(app) as client:
        view = await client.get(f"{base}/metric-view", params={**PARAMS, "metric": "ctr"})
        products = await client.get(f"{base}/channel-split/products", params=PARAMS)
    app.dependency_overrides.clear()
    assert view.status_code == 200, view.text[:300]
    assert view.json()["bottleneck"]["signals"][0]["item_id"] == "1002"
    weakest = {p["product_id"]: p["weakest_metric"] for p in products.json()["products"]}
    assert weakest["1002"] == "ctr"


_SRC = Path(__file__).resolve().parents[2] / "backend/src"

# [forbidden.exports] allows services.bottleneck_signals (S1 2026-12-30): its direct-import
# closure is the four modules named there plus their own imports, nothing else.
_PINNED_CLOSURE = {
    "juli_backend.services.bottleneck_signals",
    "juli_backend.services.bottleneck_signals.reads",
    "juli_backend.services.bottleneck_signals.screens",
    "juli_backend.core.request_memo",
    "juli_backend.models.bottleneck_signals",
    "juli_backend.repositories.bottleneck_signals",
    "juli_backend.services.shop_rules.rules",
    # their own imports
    "juli_backend.orm_base",
    "juli_backend.repositories._base",
    "juli_backend.database.exceptions",
    "juli_backend.models.run_changes",
}


def _module_file(module: str) -> Path | None:
    path = _SRC.joinpath(*module.split("."))
    if (path / "__init__.py").is_file():
        return path / "__init__.py"
    return path.with_suffix(".py") if path.with_suffix(".py").is_file() else None


def _direct_imports(module: str) -> set[str]:
    """Every juli_backend module ``module`` imports itself (``from pkg import sub`` counts sub)."""
    file = _module_file(module)
    assert file is not None, module
    package = module if file.name == "__init__.py" else module.rsplit(".", 1)[0]
    found: set[str] = set()
    for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")[: len(package.split(".")) - (node.level - 1)]
                base = ".".join(parts + ([node.module] if node.module else []))
            subs = [f"{base}.{a.name}" for a in node.names if _module_file(f"{base}.{a.name}")]
            targets = subs or [base]
        else:
            continue
        found |= {t for t in targets if t.split(".")[0] == "juli_backend" and _module_file(t)}
    return found


def test_the_signals_read_imports_only_its_pinned_closure() -> None:
    package = _SRC / "juli_backend/services/bottleneck_signals"
    start = {"juli_backend.services.bottleneck_signals"} | {
        f"juli_backend.services.bottleneck_signals.{p.stem}"
        for p in package.glob("*.py")
        if p.stem != "__init__"
    }
    seen: set[str] = set()
    todo = sorted(start)
    while todo:
        module = todo.pop()
        if module in seen:
            continue
        seen.add(module)
        todo += sorted(_direct_imports(module) - seen)
    assert len(start) >= 3, "the scan found no module of the package"
    assert seen == _PINNED_CLOSURE
