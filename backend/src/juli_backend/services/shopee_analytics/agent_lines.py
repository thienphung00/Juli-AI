"""ETL-G4: the order lines the agent tables read, built by the profit engine's own reading.

Here, in the engine package (R4 guard, D667: line money is read only by the engine until the
target.md split), and called by the chain step (``jobs/shop_chain._agent_tables``) and the
backfill (``scripts/rebuild_agent_tables.py``). The writer (``domains/agent_tables``) gets
``AgentLine`` values and reads no line itself.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.windows import Window
from juli_backend.domains.agent_tables.compute import AgentLine, pack_source_of
from juli_backend.models.shopee_profit import VN_TZ, as_vn
from juli_backend.services.shopee_analytics.engine import to_shop_lines
from juli_backend.services.shopee_analytics.loaders import load_context, load_order_lines
from juli_backend.services.shopee_profit.pack import SOURCE_UNKNOWN

#: ETL-G4: the longest span of days one order-line read covers (the backfill walks in these)
AGENT_LINES_SPAN_DAYS = 31


async def load_agent_lines(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, days: Sequence[date]
) -> list[Any]:
    """ETL-G4: the order lines of ``days`` as the agent tables read them
    (``domains.agent_tables.compute.AgentLine``), through the profit engine's own reading
    (``engine.to_shop_lines``: paid lines, catalogue-resolved items, the seller pack rule, else
    ``line_pack_count``, else single, unknown per D488): one pack implementation, read in the
    engine package so the L3 writer imports nothing above it and the money read stays the
    engine's (R4 guard, D667). ``platform`` is the shop's."""

    del platform  # the lines are the shop's own platform (``in_window``)
    wanted = sorted(set(days))
    if not wanted:
        return []
    context = await load_context(session, shop_id)
    out: list[Any] = []
    start = 0
    while start < len(wanted):
        end = start
        while (
            end + 1 < len(wanted) and (wanted[end + 1] - wanted[start]).days < AGENT_LINES_SPAN_DAYS
        ):
            end += 1
        span = set(wanted[start : end + 1])
        load = await load_order_lines(session, shop_id, Window(wanted[start], wanted[end]))
        hours = {}
        for raw in load.lines:
            moment = as_vn(raw.ordered_at)
            assert moment is not None
            hours[raw.order_ref] = moment.astimezone(VN_TZ).hour
        for sl in to_shop_lines(load.lines, context.catalog, context.rules):
            if sl.ordered_on not in span:
                continue
            unknown = sl.pack_source == SOURCE_UNKNOWN
            out.append(
                AgentLine(
                    order_ref=sl.line.order_id,
                    day=sl.ordered_on,
                    hour=hours[sl.line.order_id],
                    item_id=sl.product_id,
                    variation_id=sl.variation_id,
                    qty=sl.line.qty,
                    value=sl.line.order_value,
                    status=sl.line.status,
                    affiliate=sl.line.affiliate,
                    pack_count=None if unknown else sl.pack_count,
                    pack_source=pack_source_of(sl.pack_source),
                )
            )
        start = end + 1
    return out
