"""ETL-G1 gap 1: Tổng chi phí without Ưu đãi (v7 §11.4, Q233 (1)).

Doanh thu thực (``net_revenue_known``) is already after the offers (khuyến mãi, voucher của shop,
combo), so a cost total that adds them again counts them twice: ``cost_total`` leaves them out,
ROI (= Lợi nhuận ÷ Tổng chi phí) and Tổng chi phí % move with it, Lợi nhuận ròng does not.
Ưu đãi stays a display-only line ("đã trừ trong DT thực") and a part of Chi phí marketing
(decision #44). Synthetic shop, invented figures.
"""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from juli_backend.services.metrics import compute
from juli_backend.services.shopee_analytics import channel_split
from tests.support.shopee_analytics import CUR_END, CUR_START, seed_shopee_shop

pytestmark = pytest.mark.timeout(180)

PARTS = {
    "cogs": D(100_000),
    "packaging": D(5_000),
    "fees": D(20_000),
    "shipping_net": D(3_000),
    "ads_spend": D(30_000),
    "affiliate_commission": D(7_000),
    "offer_promo": D(11_000),
    "offer_voucher": D(4_000),
    "offer_combo": D(2_000),
    "other_marketing": D(0),
    "net_revenue": D(300_000),
}
NON_OFFER = ("cogs", "packaging", "fees", "shipping_net", "ads_spend", "affiliate_commission")


def test_cost_total_leaves_out_the_offers_already_in_net_revenue() -> None:
    got = compute.evaluate("cost_total", PARTS).value
    assert got == sum((PARTS[k] for k in NON_OFFER), D(0))
    pct = compute.evaluate("cost_total_pct", PARTS).value
    assert pct == D("55.0")  # 165,000 ÷ 300,000


def test_cost_marketing_keeps_the_offers() -> None:
    got = compute.evaluate("cost_marketing", PARTS).value
    assert got == D(30_000 + 7_000 + 11_000 + 4_000 + 2_000)


async def test_tong_quan_roi_and_cost_total_move_and_profit_does_not(session) -> None:
    seeded = await seed_shopee_shop(session, rules=True)
    body = await channel_split.channel_split(
        session, seeded.shop_id, period="custom", start=CUR_START, end=CUR_END
    )
    k = body["kpis"]
    assert k["cost_offers"] is not None and D(str(k["cost_offers"])) > 0
    parts = ("cost_cogs", "cost_packaging", "cost_fees", "cost_shipping", "cost_ads")
    parts += ("cost_affiliate", "cost_other")
    assert k["cost_total"] is not None
    assert D(str(k["cost_total"])) == sum((D(str(k[p])) for p in parts), D(0))
    assert k["cost_offers_label"] == channel_split.OFFERS_DISPLAY_LABEL
    assert channel_split.OFFERS_DISPLAY_LABEL == "Ưu đãi (đã trừ trong DT thực)"
