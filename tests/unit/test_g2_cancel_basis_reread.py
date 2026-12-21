"""batch-1220-w3 ETL-G2 gap 4, owner Q207 = (i): after the 0.3.46 upload, the order days of the
30-day window are handed out once more (``order_lines_backfill``), so the Connector's re-read
applies R1 (a Shopee order cancelled before confirmation is never paid) to the stored lines.

A day a 0.3.45 Connector already read is handed out again to a 0.3.46 Connector, never to a
0.3.45 one; a day a 0.3.46 Connector read is not handed out again. Synthetic data only.
"""

from __future__ import annotations

from datetime import date, datetime

from juli_backend.models.shopee_connector import ShopeeConnectorState
from juli_backend.services.ingest import read_days
from tests.unit.test_connector_read_days import TODAY, _order_line
from tests.unit.test_connector_read_days_1201c_fix2 import _raw
from tests.unit.test_shopee_file_datasets import _shop

DAY = date(2026, 11, 15)


async def _handed_out(session, live: str, read_by: str) -> list[date]:
    shop = await _shop(session)
    session.add(
        ShopeeConnectorState(
            shop_id=shop.id, connector_version=live, updated_at=datetime(2026, 11, 18)
        )
    )
    session.add(_order_line(shop.id, "a" * 64, datetime(2026, 11, 15, 9)))
    session.add(_raw(shop.id, "order_lines", DAY, complete=True, version=read_by))
    await session.commit()
    return await read_days.order_lines_backfill_days(session, shop.id, "shopee", TODAY)


async def test_a_day_a_0345_connector_read_is_handed_out_again_to_0346(session):
    assert DAY in await _handed_out(session, live="0.3.46", read_by="0.3.45")


async def test_a_0345_connector_is_never_handed_the_re_read(session):
    assert await _handed_out(session, live="0.3.45", read_by="0.3.45") == []


async def test_a_day_0346_read_is_not_handed_out_again(session):
    assert DAY not in await _handed_out(session, live="0.3.46", read_by="0.3.46")
