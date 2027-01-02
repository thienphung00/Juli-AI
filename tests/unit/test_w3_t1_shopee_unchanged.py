"""W3 t1 (M-2): the TikTok layer-4 work leaves every Shopee row byte-identical.

The digest below was taken from the synthetic Shopee shop (``tests.support.shopee_analytics``)
on the base commit, before any W3 change: every shop / product / source column the rebuild
writes, except the row id and ``built_at``. A W3 change that moves one Shopee number fails here.
"""

from __future__ import annotations

import hashlib
import json

from sqlalchemy import select

from juli_backend.models.shopee_metrics import (
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
    ShopeeSourceMetricsDaily,
)
from juli_backend.services.metrics.window_sum import GATE_DAY_COMPONENTS
from juli_backend.services.shopee_analytics import materialize
from tests.support.shopee_analytics import seed_shopee_shop

#: sha256 of the rows on the base commit (866ba281) was 07cd6d48…652a2d7. Re-pinned on
#: batch-1124-a for owner decisions #39 (one product ad cost: a product-day with ad spend and no
#: sale now gets its own order_lines row, profit = -ad cost; 8 such rows in the fixture) and
#: #39/#50 (ROWS_VERSION 2 -> 4 in every shop row's ``detail.rows_v``). Every other row and
#: every source row is unchanged against 3ff94165.
#: Re-pinned on batch-1125 r1-dec (owner #103, 8a): the day 2026-10-05 holds only cancelled-after-
#: confirmation lines, so product 1002 now has gmv / orders / units / line_gmv / line_orders = 0 and
#: its 275.000 GMV sits in that day's ``__residual__`` row (the shop row is unchanged). Nothing else
#: moved (dump diff against the base, all three tables).
#: Re-pinned again (owners #99 / #103, 10a + 4a): ROWS_VERSION 4 -> 5 (every shop row's
#: ``detail.rows_v``) and the day 2026-10-05 gains ``detail.cancelled_gmv`` = 275000 /
#: ``cancelled_orders`` = 1. Dump diff against the previous pin: only those ``detail`` values.
#: Re-pinned on batch-1126 r2 (owner #112, 3a): ROWS_VERSION 5 -> 6 and every shop row stores
#: ``detail.known_cost_gmv``. Dump diff against r1-tag1 (03b2d7d5): the 14 shop rows gain that key
#: and move ``rows_v``; no product or source row moved.
#: Re-pinned on batch-1130 r4 (owner #134, tag 4): the 12 shop rows with an unsettled delivered
#: order gain ``detail.fee_rate`` = "none" (the rate their fee estimate used); with that key
#: stripped the digest is the previous pin's (ead7d6e1…130dd4). Nothing else moved.
#: Re-pinned again (owner 30/11, tag 4): ROWS_VERSION 6 -> 7 moves only every shop row's
#: ``detail.rows_v`` (the previous pin is c6a2eaaa…79884f3530 at 6).
#: Re-pinned on batch-1201-a (decision #163): ROWS_VERSION 7 -> 8. Dump diff against the previous
#: pin (29a29e40…daae7c7), all three tables, 139 rows: only ``detail.rows_v`` of the 14 shop rows;
#: rebuilt with the version forced back to 7 the digest is the previous pin.
#: Re-pinned on batch-1201-f (F15): ROWS_VERSION 8 -> 9 (the fixture has no product-day read by
#: both item traffic readers); rebuilt with the version forced back to 8 the digest is the
#: previous pin (040a3953…bd03058).
#: Re-pinned on batch-1202-c (owner 02/12: the shop profit charges all real ad spend): ROWS_VERSION
#: 9 -> 10, and a day without a known-cost profit now stores minus that day's spend; only the
#: ``profit`` / ``detail`` figures of such days and ``detail.rows_v`` move. The previous pin is
#: 9c93d5cd…16b3b6d.
#: Re-pinned on batch-1203b: ROWS_VERSION 10 -> 11. Rebuilt with the version forced back to 10 the
#: digest is the previous pin (14c86f25…7c3b2cb57): only every shop row's ``detail.rows_v`` moved.
#: Re-pinned on batch-1203c: ROWS_VERSION 11 -> 12. Rebuilt with the version forced back to 11 the
#: digest is the previous pin (8c392601…e4c9506c): only every shop row's ``detail.rows_v`` moved.
#: Re-pinned on batch-1204: ROWS_VERSION 12 -> 13. With the version forced back to 12 the digest is
#: b3f81919…300a10f, the same as the batch-1204 integration base (T1-T3 only): T5, T6 and T8
#: moved no fixture row; only every shop row's ``detail.rows_v`` moved with this bump.
#: Re-pinned on batch-1205-b (B5-3): ROWS_VERSION 13 -> 14. Rebuilt with the version forced back to
#: 13 the digest is the previous pin (38426d79…dcb7a1): only every shop row's ``detail.rows_v``
#: moved; no other fixture row changed with the B5-3 partial-total rule.
#: Re-pinned on batch-1206-a (t6-x1, B6-10): ROWS_VERSION 14 -> 15. Rebuilt with the version forced
#: back to 14 the digest is the previous pin (1ae5500a…ee057e): only every shop row's
#: ``detail.rows_v`` moved; the TikTok learned-rate work touches no Shopee row.
#: Re-pinned on batch-1206-a (t6-x6, B6-12): ROWS_VERSION 15 -> 16. Rebuilt with the version forced
#: back to 15 the digest is the previous pin (1fa8dfd5…5cfb6038c): only every shop row's
#: ``detail.rows_v`` moved; a Shopee settlement never states ``fee_other``, so its fees are equal.
#: Re-pinned on batch-1208-b7 (7-C C1): ROWS_VERSION 16 -> 17. Rebuilt with the version forced back
#: to 16, and the nine ladder columns the shop day now writes left out, the digest is the previous
#: pin (a034136d...): only ``detail.rows_v`` and those nine columns moved.
#: Re-pinned on batch-8-fix: ROWS_VERSION 17 -> 19 (batch 8 A2/A3 and its rework). The fixture
#: rows built at version 17 by the code before and after batch 8 differ in exactly one shop day:
#: ``line_gmv`` 54000 -> 0, ``line_orders`` 1 -> 0 and ``detail.aov_sc_net_gmv`` 54000 -> unset,
#: its paid-then-cancelled order left out of the Seller Centre line figures (A3). The old base was
#: bf3a14f4...; with the version forced back to 17 the digest is now the previous pin below.
#: Re-pinned on batch-1217-w1-etl-w2 (G3, owner 2026-12-20): ROWS_VERSION 20 -> 21. With the
#: version forced back to 20 the digest is the D490 pin (13c0059b...): only every shop row's
#: ``detail.rows_v`` moved; the fixture has no pack-unknown line, so no cost moved.
#: Re-pinned on batch-1222-w4-engine-2 (ETL-B8 / B11, D662, D663): ROWS_VERSION 21 -> 22. Product
#: rows now store the nine ladder components (the shop row's rule: a product-day with no known
#: order stores 0). With the version forced back to 21 and those nine product columns left out the
#: digest is the previous pin (d5cbe5ea...): only the product rows' nine columns and every shop
#: row's ``detail.rows_v`` moved; no shop row column moved.
#: Re-pinned on owner-screen-1226 (v10 §6.7, D696 rule 9): ROWS_VERSION 22 -> 23. The shop row
#: and the product rows now write ``affiliate_gmv`` (the flagged lines' GMV; was one of migration
#: 140's unwritten columns). With the version forced back to 22 and ``affiliate_gmv`` left out the
#: digest is the previous pin (68038f9c...): only that column and ``detail.rows_v`` moved.
#: Re-pinned on batch-1227 (GAP-known-cost-gmv-above-gmv, D747): ROWS_VERSION 23 -> 24. The shop
#: row's ``detail`` gains the gate's four line figures. With the version forced back to 23 and
#: those four ``detail`` keys left out the digest is the previous pin (566efd85...): only
#: ``detail.rows_v`` and those keys moved. (Verifier F1: a day without a stated cancelled total
#: is not checkable, so this fixture's completeness figures are 0.)
PREVIOUS_DIGEST = "566efd85b5459575f1d4856ffd4078775ba3a4222235f3537311018811110ae7"  # at 23
BASE_DIGEST = "c3cc4bce01e67bff12d2d590d73841cd78495f32c026b4f9fc819ab5e653d553"  # D747 + F1
_SKIP = {"id", "shop_id", "built_at"}
#: the columns migration 140 added, which nothing writes since #2367 was taken out: they must be
#: empty, and the digest of every other column is the one from before it
_UNWRITTEN_140 = {
    "ShopeeShopMetricsDaily": frozenset(
        {
            "ads_clicks",
            "ads_gmv_confirmed",
            "ads_gmv_direct",
            "ads_orders",
            "ads_spend_known",
            "ads_views",
            "affiliate_commission_known",
            "cogs_known_gmv",
            "derivation_version",
            "net_revenue",
            "other_marketing",
        }
    ),
    "ShopeeProductMetricsDaily": frozenset(
        {
            "ads_clicks",
            "ads_gmv",
            "ads_gmv_confirmed",
            "ads_gmv_direct",
            "ads_orders",
            "ads_spend_known",
            "ads_views",
            "affiliate_commission_known",
            "cogs_known_gmv",
            "derivation_version",
            "net_revenue",
        }
    ),
    "ShopeeSourceMetricsDaily": frozenset({"derivation_version"}),
}


#: batch 7 C1: the shop day now writes these nine (the ladder components); the "previous pin"
#: proof leaves them out, as the build before C1 never wrote them
_WRITTEN_BY_C1 = frozenset(
    {
        "affiliate_commission",
        "cogs",
        "fees",
        "net_revenue_known",
        "offer_combo",
        "offer_promo",
        "offer_voucher",
        "packaging",
        "shipping_net",
    }
)


def _plain(
    row,
    ignore: frozenset[str] = frozenset(),
    shop_ignore: frozenset[str] = frozenset(),
    detail_ignore: frozenset[str] = frozenset(),
) -> dict:
    out = {}
    for col in type(row).__table__.columns:
        if col.name in _SKIP:
            continue
        if type(row).__name__ == "ShopeeProductMetricsDaily" and col.name in ignore:
            continue
        if type(row).__name__ == "ShopeeShopMetricsDaily" and col.name in shop_ignore:
            continue
        if col.name in _UNWRITTEN_140[type(row).__name__]:
            assert getattr(row, col.name) is None, col.name
            continue
        value = getattr(row, col.name)
        if col.name == "detail" and detail_ignore and isinstance(value, dict):
            value = {k: v for k, v in value.items() if k not in detail_ignore}
        out[col.name] = value
    return out


async def rows_digest(
    session,
    shop_id,
    ignore: frozenset[str] = frozenset(),
    shop_ignore: frozenset[str] = frozenset(),
    detail_ignore: frozenset[str] = frozenset(),
) -> str:
    parts = []
    for model, order in (
        (ShopeeShopMetricsDaily, (ShopeeShopMetricsDaily.day,)),
        (
            ShopeeProductMetricsDaily,
            (ShopeeProductMetricsDaily.day, ShopeeProductMetricsDaily.item_id),
        ),
        (
            ShopeeSourceMetricsDaily,
            (
                ShopeeSourceMetricsDaily.day,
                ShopeeSourceMetricsDaily.item_id,
                ShopeeSourceMetricsDaily.source,
            ),
        ),
    ):
        rows = (
            await session.execute(select(model).where(model.shop_id == shop_id).order_by(*order))
        ).scalars()
        parts.append([_plain(r, ignore, shop_ignore, detail_ignore) for r in rows])
    blob = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


async def test_the_shopee_fixture_rows_are_byte_identical_to_the_base(session):
    seeded = await seed_shopee_shop(session, materialized=False)
    report = await materialize.backfill_shop(session, seeded.shop_id)
    assert report.days_written > 0
    assert await rows_digest(session, seeded.shop_id) == BASE_DIGEST


async def test_with_the_rows_version_forced_back_the_digest_is_the_previous_pin(
    session, monkeypatch
):
    monkeypatch.setattr(materialize, "ROWS_VERSION", 23)
    seeded = await seed_shopee_shop(session, materialized=False)
    await materialize.backfill_shop(session, seeded.shop_id)
    # D747: the shop row's four gate line figures were not written at 23; leave them out
    digest = await rows_digest(
        session, seeded.shop_id, detail_ignore=frozenset(GATE_DAY_COMPONENTS)
    )
    assert digest == PREVIOUS_DIGEST
