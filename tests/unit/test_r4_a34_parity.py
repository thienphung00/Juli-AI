"""R4-A34: the three A-34 readers read through ``facts.a34_days`` and no number moves.

Parity pins (green on the base too, by design): one synthetic A-34 fixture, the output of
``_before_totals``, ``load_product_days`` and ``window_totals`` held to literal values worked out
by hand. The loader tests are red on the base (the module does not exist there).
"""

from __future__ import annotations

import ast
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from juli_backend.models.models import AnalyticsPerformanceInterval
from juli_backend.services.action_cards import card_groups
from juli_backend.services.action_cards.optimize_product_cards import load_product_days
from juli_backend.services.lever_flows.measurement import ChannelRow, window_totals
from tests.support.builders import make_tenant

LAUNCH = date(2026, 10, 16)
FIRST, LAST = LAUNCH - timedelta(days=14), LAUNCH - timedelta(days=1)


def _row(shop_id: uuid.UUID, product: str, day: date, grain: str = "product", **kw: Any) -> Any:
    kw.setdefault("end_date", day + timedelta(days=1))
    return AnalyticsPerformanceInterval(
        id=uuid.uuid4(),
        shop_id=shop_id,
        snapshot_key=f"t:{grain}:{product}:{day.isoformat()}:{kw.get('sku', '')}",
        grain=grain,
        start_date=day,
        tiktok_product_id=product,
        update_time=datetime(2026, 10, 1),
        **{k: v for k, v in kw.items() if k != "sku"},
    )


def _traffic(card: tuple[int, int], video: tuple[int, int]) -> dict[str, Any]:
    return {
        "PRODUCT_CARD": {"impressions": card[0], "clicks": card[1]},
        "VIDEO": {"impressions": video[0], "clicks": video[1]},
    }


@pytest.fixture
async def seeded(session: Any) -> uuid.UUID:
    _user, shop = await make_tenant(session)
    d = LAUNCH
    session.add_all(
        [
            _row(
                shop.id,
                "pA",
                d - timedelta(days=3),
                gmv=Decimal(1_000_000),
                sku_orders=10,
                items_sold=12,
                impressions=500,
                clicks=20,
                traffic_breakdown=_traffic((200, 8), (300, 12)),
            ),
            _row(
                shop.id,
                "pA",
                d - timedelta(days=1),
                gmv=Decimal(500_000),
                sku_orders=5,
                items_sold=6,
                impressions=300,
                clicks=10,
                traffic_breakdown=_traffic((100, 4), (200, 6)),
            ),
            _row(
                shop.id,
                "pB",
                d - timedelta(days=2),
                gmv=Decimal(200_000),
                sku_orders=2,
                items_sold=2,
                impressions=100,
                clicks=5,
                traffic_breakdown=_traffic((60, 3), (40, 2)),
            ),
            # outside the 14 days before launch: never read by _before_totals
            _row(shop.id, "pA", d - timedelta(days=20), gmv=Decimal(999), sku_orders=1),
            # product row without sku_orders -> the sum of its SKU rows (3 + 4)
            _row(
                shop.id,
                "pC",
                d - timedelta(days=1),
                gmv=Decimal(70),
                orders_count=9,
                impressions=10,
                clicks=1,
            ),
            _row(
                shop.id,
                "pC",
                d - timedelta(days=1),
                "sku",
                sku="s1",
                gmv=Decimal(30),
                sku_orders=3,
                items_sold=3,
            ),
            _row(
                shop.id,
                "pC",
                d - timedelta(days=1),
                "sku",
                sku="s2",
                gmv=Decimal(40),
                sku_orders=4,
                items_sold=5,
            ),
            # product row without sku_orders and without SKU rows -> orders_count
            _row(shop.id, "pE", d - timedelta(days=1), gmv=Decimal(5), orders_count=4),
            # SKU rows only -> the SKU sums
            _row(
                shop.id,
                "pF",
                d - timedelta(days=1),
                "sku",
                sku="s1",
                gmv=Decimal(8),
                sku_orders=2,
                items_sold=2,
            ),
            # a multi-day window is not a daily row
            _row(
                shop.id,
                "pA",
                d - timedelta(days=9),
                end_date=d - timedelta(days=2),
                gmv=Decimal(777),
                sku_orders=7,
            ),
        ]
    )
    await session.flush()
    return shop.id


async def test_before_totals_pin_total_channel(session: Any, seeded: uuid.UUID) -> None:
    group: Any = SimpleNamespace(launched_on=LAUNCH, channel="total")
    got = await card_groups._before_totals(
        session,
        seeded,
        group,
        {"pA": "treated", "pB": "control"},
    )
    assert got == {
        "treated": {"impressions": 800.0, "clicks": 30.0, "orders": 22.0, "gmv": 1_500_000.0 + 777},
        "control": {"impressions": 100.0, "clicks": 5.0, "orders": 2.0, "gmv": 200_000.0},
    }


async def test_before_totals_pin_channel_traffic_only(session: Any, seeded: uuid.UUID) -> None:
    group: Any = SimpleNamespace(launched_on=LAUNCH, channel="product_card")
    got = await card_groups._before_totals(
        session,
        seeded,
        group,
        {"pA": "treated", "pB": "control"},
    )
    assert (got["treated"]["impressions"], got["treated"]["clicks"]) == (300.0, 12.0)
    assert (got["control"]["impressions"], got["control"]["clicks"]) == (60.0, 3.0)
    assert (got["treated"]["gmv"], got["control"]["gmv"]) == (1_500_777.0, 200_000.0)


async def test_load_product_days_pin(session: Any, seeded: uuid.UUID) -> None:
    got = await load_product_days(session, seeded, FIRST, LAST)

    def flat(pid: str) -> list[tuple[Any, ...]]:
        return [
            (p.day, p.impressions, p.clicks, p.sku_orders, p.items_sold, p.gmv, sorted(p.channels))
            for p in got[pid]
        ]

    assert sorted(got) == ["pA", "pB", "pC", "pE", "pF"]
    a = flat("pA")
    assert [x[0] for x in a] == [LAUNCH - timedelta(days=3), LAUNCH - timedelta(days=1)]
    assert a[0][1:] == (
        Decimal(500),
        Decimal(20),
        Decimal(10),
        Decimal(12),
        Decimal(1_000_000),
        ["PRODUCT_CARD", "VIDEO"],
    )
    assert flat("pC")[0][3:6] == (Decimal(7), Decimal(0), Decimal(70))
    assert flat("pE")[0][3] == Decimal(4)
    assert flat("pF")[0][3:6] == (Decimal(2), Decimal(2), Decimal(8))


def test_window_totals_pin() -> None:
    rows = [
        SimpleNamespace(
            start_date=date(2026, 10, 1),
            impressions=100,
            clicks=10,
            sku_orders=2,
            items_sold=3,
            gmv=Decimal(500),
            ctr=Decimal("0.1"),
            conversion_rate=Decimal("0.2"),
            click_to_order_rate=None,
        ),
        ChannelRow(date(2026, 10, 2), Decimal(50), Decimal(5), gmv=Decimal(250)),
        SimpleNamespace(
            start_date=date(2026, 10, 9),
            impressions=1,
            clicks=1,
            sku_orders=1,
            items_sold=1,
            gmv=Decimal(9),
            ctr=None,
            conversion_rate=None,
            click_to_order_rate=None,
        ),
    ]
    got = window_totals(rows, date(2026, 10, 1), date(2026, 10, 3))
    assert (got.days, got.impressions, got.clicks, got.sku_orders, got.items_sold, got.gmv) == (
        2,
        Decimal(150),
        Decimal(15),
        Decimal(2),
        Decimal(3),
        Decimal(750),
    )
    assert (got.ctr_mean, got.ctor_mean) == (Decimal("0.1"), Decimal("0.2"))


async def test_loader_product_rows_window_and_grain(session: Any, seeded: uuid.UUID) -> None:
    from juli_backend.facts import a34_days

    rows = await a34_days.load_product_rows(session, seeded, ["pA"], FIRST, LAST)
    assert sorted((r.start_date, r.gmv) for r in rows) == [
        (LAUNCH - timedelta(days=9), Decimal(777)),
        (LAUNCH - timedelta(days=3), Decimal(1_000_000)),
        (LAUNCH - timedelta(days=1), Decimal(500_000)),
    ]


async def test_loader_day_rows_sums_sku_rows_per_product_day(
    session: Any, seeded: uuid.UUID
) -> None:
    from juli_backend.facts import a34_days

    products, skus = await a34_days.load_product_day_rows(session, seeded, FIRST, LAST)
    assert len(products) == 6  # 5 daily product rows + the multi-day window (caller filters)
    by_product = {s.tiktok_product_id: s for s in skus}
    assert sorted(by_product) == ["pC", "pF"]
    assert (by_product["pC"].sku_orders, by_product["pC"].items_sold) == (7, 8)
    assert Decimal(str(by_product["pC"].gmv)) == Decimal(70)


def test_the_three_readers_no_longer_name_the_model_columns() -> None:
    from juli_backend.facts import a34_days

    root = Path(a34_days.__file__).parents[1] / "services"
    for rel in ("action_cards/optimize_product_cards.py", "lever_flows/measurement.py"):
        src = (root / rel).read_text()
        assert "AnalyticsPerformanceInterval.gmv" not in src, rel
    tree = ast.parse((root / "action_cards/card_groups.py").read_text())
    fn = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "_before_totals"
    )
    assert "AnalyticsPerformanceInterval" not in ast.unparse(fn)
