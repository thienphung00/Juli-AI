"""ETL-B5: the one step a screen route calls to put the stored signals on its body.

The routes call these AFTER their read cache (``kpi_cache.read_cache``): the signals writer's Core
DELETE + INSERT bumps no ``data_version``, so a signal block cached inside a body would outlive
the rows it came from. The step adds keys or replaces one value; every other key of the body is
kept as it is.

D690 / D853: only a shop whose ``bottleneck_engine`` switch is on reads the signals (``switch``,
the caller's ``shop_rules.rules.bottleneck_engine_on``; an Ops-only shop rule, off by default).
Any other shop keeps today's body: ``weakest_metric`` stays
``channel_split``'s, and ``bottleneck`` is the ``off`` block (state ``off``, no window, no
signals), so the response keys are the same either way.

- :func:`with_signals`: the Phân tích body gains ``bottleneck`` (state, window, end day, stale,
  the ranked signals; one product's only when the view is scoped to one).
- :func:`with_weakest_metric`: the builder's product list keeps ``weakest_metric`` per product,
  for a switched-on shop the product's first-ranked funnel signal (``None`` without one, or when
  nothing is judged), and gains ``bottleneck`` without the list (the state the builder shows).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.services.bottleneck_signals.reads import OFF, SwitchRead, screen_signals


async def with_signals(
    session: AsyncSession,
    shop_id: uuid.UUID,
    body: dict[str, Any],
    *,
    switch: SwitchRead | None,
    item_id: str | None = None,
) -> dict[str, Any]:
    read = await screen_signals(session, shop_id, switch, item_id=item_id)
    return {**body, "bottleneck": read.as_json()}


async def with_weakest_metric(
    session: AsyncSession,
    shop_id: uuid.UUID,
    body: dict[str, Any],
    *,
    switch: SwitchRead | None,
) -> dict[str, Any]:
    read = await screen_signals(session, shop_id, switch)
    if read.state == OFF:  # D690: today's picker (channel_split) keeps its value
        return {**body, "bottleneck": read.state_json()}
    weakest = read.weakest_metric_by_product()
    products = [
        {**p, "weakest_metric": weakest.get(str(p.get("product_id")))}
        for p in body.get("products", [])
    ]
    return {**body, "products": products, "bottleneck": read.state_json()}


__all__ = ["with_signals", "with_weakest_metric"]
