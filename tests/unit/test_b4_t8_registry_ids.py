"""Batch 4 T8-8: the registry ids T5 reads for placed ad GMV and the channel overlap."""

from __future__ import annotations

from decimal import Decimal

from juli_backend.services.metrics import METRICS
from juli_backend.services.metrics.compute import raw_value

D = Decimal


def test_placed_ad_gmv_is_the_ads_report_placed_gmv() -> None:
    assert METRICS["placed_ad_gmv"].components == ("ads_gmv_platform",)
    assert raw_value("placed_ad_gmv", {"ads_gmv_platform": D(700)}) == D(700)


def test_channel_overlap_is_ads_plus_affiliate_over_the_total() -> None:
    comps = {"ads_gmv_platform": D(700), "affiliate_gmv": D(500), "gmv": D(1000)}
    assert raw_value("channel_overlap_gmv", comps) == D(200)


def test_channel_overlap_is_never_negative() -> None:
    comps = {"ads_gmv_platform": D(100), "affiliate_gmv": D(100), "gmv": D(1000)}
    assert raw_value("channel_overlap_gmv", comps) == D(0)


def test_channel_overlap_is_unknown_when_a_part_is_missing() -> None:
    comps = {"ads_gmv_platform": None, "affiliate_gmv": D(500), "gmv": D(1000)}
    assert raw_value("channel_overlap_gmv", comps) is None
