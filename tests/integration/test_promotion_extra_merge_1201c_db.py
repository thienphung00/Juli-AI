"""batch-1201-c fix3 A on real Postgres (``jsonb ||``), as ``juli_app`` under RLS, through the
gateway: a 0.3.37 programme snapshot and a ``combo_settings`` read that share one
``platform_promotions`` key (the combo's start day) give the same row in either posting order,
and the combo's id and tiers survive. Synthetic tenants and values only; the SQLite twin is
``tests/unit/test_promotion_extra_merge_1201c.py``.

Isolation: ``shopee_tenants`` is module-scoped and every post commits, so each case writes its
OWN programme name.
"""

from __future__ import annotations

import pytest

from tests.integration.test_shopee_precedence_db import _post, _query
from tests.support.postgres import requires_postgres
from tests.unit.test_promotion_extra_merge_1201c import (
    EARLY,
    LATE,
    TIERS,
    _combo_post,
    _snapshot_post,
)

pytestmark = [requires_postgres]

ROW = (
    "SELECT extra, status FROM public.platform_promotions "
    "WHERE program_name = :name AND order_type = 'none'"
)


def _named(body: dict, name: str) -> dict:
    body["rows"][0]["program_name"] = name
    return body


async def _send(shop_id, name: str, posts) -> tuple:
    assert await _query(shop_id, ROW, name=name) == []  # the key starts empty
    for dataset, body in posts:
        await _post(shop_id, dataset, _named(body, name))
    (row,) = await _query(shop_id, ROW, name=name)
    return tuple(row)


@pytest.mark.parametrize("combo_capture,snapshot_capture", [(EARLY, LATE), (LATE, EARLY)])
async def test_either_posting_order_keeps_the_combo_id_and_tiers(
    shopee_tenants, combo_capture, snapshot_capture
):
    a, _b = shopee_tenants
    tag = "late-combo" if combo_capture == LATE else "late-snapshot"

    def posts():
        return (
            ("combo_settings", _combo_post(combo_capture)),
            ("promotions", _snapshot_post(snapshot_capture)),
        )

    combo, snapshot = posts()
    first = await _send(a.shop_id, f"Combo {tag} A", [combo, snapshot])
    combo, snapshot = posts()
    second = await _send(a.shop_id, f"Combo {tag} B", [snapshot, combo])
    assert first == second
    extra, status = first
    assert extra["combo_id"] == 7001 and extra["tiers"] == TIERS
    assert status == ("2" if combo_capture == LATE else "Đang diễn ra")
