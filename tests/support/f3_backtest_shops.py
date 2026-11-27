"""F3: synthetic fixture shops with past changes whose true effect is known (invented figures).

Each shop has 12 products in two categories (same price range); the true effect differs by
category, so the similar-products level (same category, price ±30 %) is closer to a product's
own outcome than the whole shop. Seeded: the same seed gives the same shop.

* ``voucher_shop`` -- 60 days; a shop voucher with a 200.000đ minimum ran days 30-59; on those
  days an order within 20 % under the minimum moves up to it with probability rho (A 35 %,
  B 10 %).
* ``combo_shop`` -- 60 days; a "mua 2" combo ran days 30-59; a one-unit order takes a second unit
  with probability reach (A 30 %, B 5 %).
* ``price_shop`` -- 90 days of orders per product against its discount depth (15 days at 10 %
  off); the orders lift per 1 % cut is A 3 %, B 0,5 %; ``response_pool`` holds each product's
  measured response (``shopee_builder.response``), as the builder loads it.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from juli_backend.services.shopee_builder import response
from juli_backend.services.shopee_profit.order_profit import OrderLine

START = date(2026, 9, 1)
CATS = {"A": ("Nhà cửa", "Bếp", "Găng tay"), "B": ("Làm đẹp", "Môi", "Son")}
MINIMUM = Decimal(200_000)


def _poisson(rng: random.Random, lam: float) -> int:
    k, p, limit = 0, 1.0, math.exp(-lam)
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


@dataclass
class FakeShop:
    """What the evidence step-down reads of a ``RecoEnv``."""

    lines: list[OrderLine]
    catalog: dict[str, Any]
    vouchers: list[Any] = field(default_factory=list)
    response_by_item: dict[str, Any] = field(default_factory=dict)
    response_pool: dict[str, Any] = field(default_factory=dict)
    response_shop: Any = None
    calibration: dict[Any, Any] = field(default_factory=dict)
    pooled_calibration: dict[Any, Any] = field(default_factory=dict)
    sim: Any = None

    @property
    def ctx(self) -> Any:
        return SimpleNamespace(catalog=SimpleNamespace(items=self.catalog))

    @property
    def view(self) -> Any:
        """The profit pairs: every line at a 20 % contribution (invented)."""
        return SimpleNamespace(
            pairs=[
                (ln, SimpleNamespace(contribution=ln.order_value / 5, excluded_reason=None))
                for ln in self.lines
            ]
        )

    def lines_for(self, items: Sequence[str] | None) -> list[OrderLine]:
        if items is None:
            return list(self.lines)
        wanted = set(items)
        hit = {ln.order_id for ln in self.lines if ln.product_id in wanted}
        return [ln for ln in self.lines if ln.order_id in hit]


def _catalog(rng: random.Random) -> tuple[dict[str, Any], dict[str, str]]:
    catalog, cat_of = {}, {}
    for k in range(12):
        cat = "A" if k < 6 else "B"
        item = f"p{k:02d}"
        price = Decimal(rng.randrange(165_000, 190_000, 1_000))
        catalog[item] = SimpleNamespace(
            category_path=CATS[cat], current_price=price, list_price=price
        )
        cat_of[item] = cat
    return catalog, cat_of


def voucher_shop(seed: int, rho: dict[str, float] | None = None) -> FakeShop:
    rng = random.Random(seed)
    rho = rho or {"A": 0.35, "B": 0.10}
    catalog, cat_of = _catalog(rng)
    lines: list[OrderLine] = []
    n = 0
    for d in range(60):
        day = START + timedelta(days=d)
        on = d >= 30
        for item, info in catalog.items():
            for _ in range(_poisson(rng, 4.0)):
                n += 1
                price = info.current_price * Decimal(str(round(rng.uniform(0.95, 1.05), 4)))
                value = price
                near = MINIMUM * Decimal("0.8") <= value < MINIMUM
                if on and near and rng.random() < rho[cat_of[item]]:
                    price = MINIMUM * Decimal(str(round(rng.uniform(1.0, 1.15), 4)))
                lines.append(
                    OrderLine(f"o{n}", f"{item}-s", item, day, 1, price, price.quantize(Decimal(1)))
                )
    voucher = SimpleNamespace(
        min_spend=MINIMUM,
        starts_at=(START + timedelta(days=30)).isoformat(),
        ends_at=(START + timedelta(days=59)).isoformat(),
    )
    return FakeShop(lines, catalog, vouchers=[voucher])


def small_voucher_shop(seed: int, rho: float = 0.5) -> FakeShop:
    """A small shop: 3 products, ~2 orders a day over 90 days; three past 15-day vouchers with a
    200.000đ minimum (days 10-24, 40-54, 70-84); on their days an order within 20 % under the
    minimum moves up to it with probability ``rho``."""
    rng = random.Random(seed)
    catalog, _ = _catalog(rng)
    catalog = dict(list(catalog.items())[:3])
    runs = ((10, 24), (40, 54), (70, 84))
    lines: list[OrderLine] = []
    n = 0
    for d in range(90):
        day = START + timedelta(days=d)
        on = any(a <= d <= b for a, b in runs)
        for item, info in catalog.items():
            for _ in range(_poisson(rng, 2 / 3)):
                n += 1
                price = info.current_price * Decimal(str(round(rng.uniform(0.95, 1.05), 4)))
                if on and MINIMUM * Decimal("0.8") <= price < MINIMUM and rng.random() < rho:
                    price = MINIMUM * Decimal(str(round(rng.uniform(1.0, 1.15), 4)))
                p = price.quantize(Decimal(1))
                lines.append(OrderLine(f"o{n}", f"{item}-s", item, day, 1, p, p))
    vouchers = [
        SimpleNamespace(
            min_spend=MINIMUM,
            starts_at=(START + timedelta(days=a)).isoformat(),
            ends_at=(START + timedelta(days=b)).isoformat(),
        )
        for a, b in runs
    ]
    return FakeShop(lines, catalog, vouchers=vouchers)


def combo_shop(seed: int, reach: dict[str, float] | None = None) -> FakeShop:
    rng = random.Random(seed)
    reach = reach or {"A": 0.30, "B": 0.05}
    catalog, cat_of = _catalog(rng)
    lines: list[OrderLine] = []
    n = 0
    for d in range(60):
        day = START + timedelta(days=d)
        on = d >= 30
        for item, info in catalog.items():
            for _ in range(_poisson(rng, 4.0)):
                n += 1
                qty = 1 if rng.random() < 0.85 else 2
                if on and qty == 1 and rng.random() < reach[cat_of[item]]:
                    qty = 2
                bundle = Decimal(10_000) if on and qty >= 2 else Decimal(0)
                p = info.current_price
                lines.append(
                    OrderLine(f"o{n}", f"{item}-s", item, day, qty, p, p, bundle_discount=bundle)
                )
    return FakeShop(lines, catalog)


def price_shop(seed: int, per_pct: dict[str, float] | None = None) -> FakeShop:
    rng = random.Random(seed)
    per_pct = per_pct or {"A": 0.03, "B": 0.005}
    catalog, cat_of = _catalog(rng)
    start, end = START, START + timedelta(days=89)
    pool = {}
    for item in catalog:
        cut_days = set(rng.sample(range(90), 15))
        depth = {start + timedelta(days=d): (0.10 if d in cut_days else 0.0) for d in range(90)}
        counts: dict[date, int] = defaultdict(int)
        for d in range(90):
            day = start + timedelta(days=d)
            lam = 5.0 * (1 + per_pct[cat_of[item]] * 10 if d in cut_days else 1)
            counts[day] = _poisson(rng, lam)
        got = response.product_response(counts, depth, start, end)
        if got is not None:
            pool[item] = got
    return FakeShop([], catalog, response_pool=pool, response_shop=response.shop_response(pool))


__all__ = ["FakeShop", "combo_shop", "price_shop", "small_voucher_shop", "voucher_shop"]
