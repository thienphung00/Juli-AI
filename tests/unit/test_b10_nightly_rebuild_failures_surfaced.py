"""B10-nightly-rebuild-warnings-x (batch-1217 W1 t2): the nightly rebuild failures are surfaced.

``shop_metrics_nightly_rebuild_failed`` / ``shopee_metrics_outdated_rebuild_failed`` were logged
every night as WARNING (root cause: ``juli_app`` lacked DELETE on ``source_metrics_daily``, fixed
by migration 156). Two gaps let it run for a week unseen:

- a failed ``rebuild_outdated`` left its days as they were: a day of an OLDER ``rows_v`` was never
  marked, so the Ops outdated-days alert (batch 1216 A4, explicit marks only) never listed it;
- the failure lines were WARNING with a raw traceback, not an ERROR naming type and frames.

Now a failed ``rebuild_outdated`` marks its days (the alert sees them after 48 h), and every
day-rebuild failure line is an ERROR with ``type=…`` and no exception text. Synthetic ids.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from juli_backend.models import ShopeeShopMetricsDaily
from juli_backend.services.shopee_analytics import materialize
from tests.unit.test_b1216_t2_failed_rebuild_outdated import DAYS, _rows_v, _seeded
from tests.unit.test_w3_t1_tiktok_layer4 import D4

SECRET = "value-that-must-not-be-logged"


async def _boom(*_a, **_k):
    raise SQLAlchemyError(SECRET)


async def _old_version(session, shop_id) -> None:
    """Every stored day built by the previous rule (what a ROWS_VERSION bump leaves)."""
    rows = (
        (
            await session.execute(
                select(ShopeeShopMetricsDaily).where(ShopeeShopMetricsDaily.shop_id == shop_id)
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        row.detail = {**(row.detail or {}), materialize.ROWS_VERSION_KEY: 19}
    await session.commit()


def _line(caplog, event: str) -> logging.LogRecord:
    (record,) = [r for r in caplog.records if r.getMessage().startswith(event)]
    return record


async def test_a_failed_rebuild_outdated_marks_an_old_version_day(session, monkeypatch, caplog):
    shop = await _seeded(session)
    await _old_version(session, shop.id)
    monkeypatch.setattr(materialize, "_upsert_sources", _boom)
    with caplog.at_level(logging.WARNING, logger=materialize.__name__):
        assert await materialize.rebuild_outdated(session, shop.id) == 0
    await session.commit()
    found = await _rows_v(session, shop.id)
    assert {found[d] for d in DAYS} == {materialize.OUTDATED_MARK}
    record = _line(caplog, "shopee_metrics_outdated_rebuild_failed")
    assert record.levelno == logging.ERROR
    assert "type=SQLAlchemyError" in record.getMessage()
    assert record.exc_info is None and SECRET not in record.getMessage()
    assert getattr(record, "error_type", None) == "SQLAlchemyError"


async def test_a_failed_nightly_rebuild_recent_is_an_error_without_values(
    session, monkeypatch, caplog
):
    shop = await _seeded(session)
    monkeypatch.setattr(materialize, "_upsert_sources", _boom)
    with caplog.at_level(logging.WARNING, logger=materialize.__name__):
        assert await materialize.rebuild_recent(session, shop.id, today=D4) == 0
    record = _line(caplog, "shop_metrics_nightly_rebuild_failed")
    assert record.levelno == logging.ERROR
    assert "type=SQLAlchemyError" in record.getMessage()
    assert record.exc_info is None and SECRET not in record.getMessage()


async def test_a_failed_write_hook_is_an_error_without_values(session, monkeypatch, caplog):
    shop = await _seeded(session)
    monkeypatch.setattr(materialize, "_upsert_sources", _boom)
    with caplog.at_level(logging.WARNING, logger=materialize.__name__):
        await materialize.after_ingest(
            session, shop.id, platform="tiktok", dataset="analytics", start=DAYS[0], end=D4
        )
    record = _line(caplog, "shopee_metrics_rebuild_failed")
    assert record.levelno == logging.ERROR and SECRET not in record.getMessage()
    assert record.exc_info is None


async def test_a_failed_mark_logs_type_and_location_without_values(session, monkeypatch, caplog):
    """``mark_failed``'s own line follows the same safe-logging rule (verifier finding, t2)."""
    shop = await _seeded(session)
    monkeypatch.setattr(materialize, "mark_outdated", _boom)
    with caplog.at_level(logging.WARNING, logger=materialize.__name__):
        await materialize.mark_failed(session, shop.id, DAYS)
    record = _line(caplog, "shopee_metrics_mark_outdated_failed")
    assert record.exc_info is None and SECRET not in record.getMessage()
    assert "type=SQLAlchemyError" in record.getMessage()
    assert getattr(record, "error_type", None) == "SQLAlchemyError"
