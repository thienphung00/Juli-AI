"""batch-1201-c fix3 A (verify-c3 finding A): a programme snapshot never erases a combo's id/tiers.

The 0.3.37 ``promotions`` snapshot keys a programme on its own start day (C9); a ``combo_settings``
read on that same day has the same ``platform_promotions`` key. The snapshot's ``extra`` is empty
(no numbers, no combo id), so a plain replace dropped ``combo_id`` / ``tiers`` and the combo
read-back lost its row. Rule: ``extra`` merges key by key under the same precedence as the other
columns (a winner's keys replace, keys it does not carry stay), so either posting order of the two
posts -- whichever capture is newer -- gives the same row. Synthetic values only (SQLite); the
Postgres twin is ``tests/integration/test_promotion_extra_merge_1201c_db.py``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from juli_backend.models.platform_data import PlatformPromotion
from juli_backend.services import ingest as svc
from tests.unit.test_shopee_file_datasets import _rows, _shop

NOW = datetime(2026, 11, 4, 3, 0)  # naive UTC
START_DAY = "2026-11-02"
EARLY = "2026-11-03T01:00:00+00:00"
LATE = "2026-11-03T02:00:00+00:00"
NAME = "Combo mua 2 giảm 5%"
TIERS = [{"qty": 2, "value": 5}, {"qty": 3, "value": 10}]


def _combo_post(captured_at: str) -> dict[str, Any]:
    """A ``combo_settings`` read made on the combo's own start day (same key as the snapshot)."""
    row = {
        "combo_id": "7001",
        "program_name": NAME,
        "starts_at": f"{START_DAY}T18:06:40",
        "ends_at": "2026-11-25T16:46:40",
        "status": "2",
        "product_count": 2,
        "usage_limit": 5,
        "discount_type": "pct",
        "tiers": TIERS,
    }
    return {
        "source": "extension",
        "source_version": "0.3.37",
        "captured_at": captured_at,
        "period": {"start": START_DAY, "end": START_DAY, "granularity": "period"},
        "order_type": None,
        "rows": [row],
    }


def _snapshot_post(captured_at: str) -> dict[str, Any]:
    """The 0.3.37 programme list row for the same combo (no numbers, no id, empty extra)."""
    row = {
        "program_name": NAME,
        "promo_type": "Combo Khuyến Mãi",
        "starts_at": f"{START_DAY}T18:06:40",
        "ordinal": 0,
        "ends_at": "2026-11-26T10:00:00",
        "status": "Đang diễn ra",
    }
    return {
        "source": "extension",
        "source_version": "0.3.37",
        "captured_at": captured_at,
        "period": {"start": "2026-11-03", "end": "2026-11-03", "granularity": "period"},
        "order_type": None,
        "rows": [row],
    }


async def _post(session, shop, dataset: str, body: dict[str, Any]) -> None:
    await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=svc.IngestBody.model_validate(body),
        token_id=None,
        now=NOW,
    )


async def _row(session, shop, posts) -> tuple:
    for dataset, body in posts:
        await _post(session, shop, dataset, body)
    (row,) = await _rows(session, PlatformPromotion, shop)  # one key: the two posts met
    return (row.extra, row.status, row.ends_at)


@pytest.mark.parametrize("combo_capture,snapshot_capture", [(EARLY, LATE), (LATE, EARLY)])
async def test_either_posting_order_keeps_the_combo_id_and_tiers(
    session, combo_capture, snapshot_capture
):
    combo = ("combo_settings", _combo_post(combo_capture))
    snapshot = ("promotions", _snapshot_post(snapshot_capture))
    first = await _row(session, await _shop(session), [combo, snapshot])
    second = await _row(session, await _shop(session), [snapshot, combo])
    assert first == second  # posting order never changes the stored row
    extra, status, _ends = first
    assert extra["combo_id"] == 7001
    assert extra["tiers"] == TIERS and extra["discount_type"] == "pct"
    newer_status = "2" if combo_capture == LATE else "Đang diễn ra"
    assert status == newer_status  # the plain columns still follow the newer capture


async def test_a_newer_combo_read_still_replaces_its_own_keys(session):
    shop = await _shop(session)
    await _post(session, shop, "combo_settings", _combo_post(EARLY))
    changed = _combo_post(LATE)
    changed["rows"][0]["tiers"] = [{"qty": 2, "value": 8}]
    await _post(session, shop, "combo_settings", changed)
    (row,) = await _rows(session, PlatformPromotion, shop)
    assert row.extra["tiers"] == [{"qty": 2, "value": 8}]


async def test_an_older_equal_rank_post_only_adds_missing_extra_keys(session):
    shop = await _shop(session)
    await _post(session, shop, "promotions", _snapshot_post(LATE))
    await _post(session, shop, "combo_settings", _combo_post(EARLY))  # older, posted later
    (row,) = await _rows(session, PlatformPromotion, shop)
    assert row.extra["combo_id"] == 7001  # the missing keys are added
    assert row.status == "Đang diễn ra"  # the older capture changes no plain column
    assert row.ends_at == datetime(2026, 11, 26, 10, 0)
