"""B10-cancelled-complete-none-x (TD-13, owner D350 / B5-3 Q95).

While Shopee's cancelled or returned total covers under 100 % of the days, every figure derived
from it is unknown (``None``, a dash); the cancelled / refund figures keep what Shopee states.
Synthetic figures only."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from juli_backend.services.analytics_agent.registry_reads import order_outcomes

COMPS = {
    "gmv": D(1_000_000), "cancelled_gmv": D(100_000), "in_transit_gmv": D(200_000),
    "returned_gmv": D(50_000), "cancelled_orders": D(2), "in_transit_orders": D(3),
    "returned_orders": D(1), "payout": D(500_000), "unknown_status_gmv": D(0),
}  # fmt: skip


@pytest.mark.parametrize(
    ("cancelled_complete", "returned_complete", "delivered"),
    [
        (True, True, D(650_000)),
        (False, True, None),
        (True, False, None),
        (False, False, None),
    ],
)
def test_delivered_revenue_is_unknown_while_either_total_is_partial(
    cancelled_complete, returned_complete, delivered
):
    out = order_outcomes(
        COMPS, cancelled_complete=cancelled_complete, returned_complete=returned_complete
    )
    assert out["delivered_revenue"] == delivered
    # the stated rows keep Shopee's (partial) totals; line / income figures are unaffected
    assert out["cancelled_gmv"] == D(100_000) and out["cancelled_orders"] == D(2)
    assert out["refund_gmv"] == D(50_000)
    assert out["in_transit_gmv"] == D(200_000) and out["payout"] == D(500_000)


def test_the_flags_default_to_complete_so_todays_callers_are_unchanged():
    assert order_outcomes(COMPS) == order_outcomes(
        COMPS, cancelled_complete=True, returned_complete=True
    )


def test_parity_with_the_dashboards_delivered_unknown_rule():
    """The bridge's _delivered_unknown (in the engine since D673): partial cancelled coverage ->
    the derived row is a dash."""
    from types import SimpleNamespace

    from juli_backend.services.shopee_analytics.revenue_lines import _delivered_unknown

    view = SimpleNamespace(
        window_totals=SimpleNamespace(cancelled_unknown=False, cancelled_complete=False)
    )
    assert _delivered_unknown(view, [], True) is True
    assert order_outcomes(COMPS, cancelled_complete=False)["delivered_revenue"] is None
