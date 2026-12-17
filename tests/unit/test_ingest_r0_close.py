"""ETL-R0 close (batch-1217-w1, track t1-r0-close): the gateway's order-type rules for the
ads keyword settings snapshot (R0-kwsettings-order-type, R0-kwsettings-confirmed-adsonly; D485)."""

from __future__ import annotations

import pytest

from juli_backend.services import ingest as svc
from juli_backend.services.ingest import gateway
from juli_backend.services.ingest.gateway import IngestRejected
from tests.support.builders import make_tenant
from tests.support.consent import grant_service_consent
from tests.unit.test_ingest_connector_contract import R0_NOW, _body


@pytest.mark.parametrize("order_type", ["placed", "confirmed", "paid"])
async def test_keyword_settings_accepts_and_ignores_any_posted_order_type(session, order_type):
    """One rule (D485): the settings snapshot has no order type, so whatever an old Connector
    posts is ignored, including "confirmed" (never ``ads_order_type_confirmed``)."""
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    body = _body("ads_keyword_settings.body.json").model_copy(update={"order_type": order_type})
    result = await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="ads_keyword_settings",
        body=body,
        token_id=None,
        now=R0_NOW,
    )
    assert result.rows == 2


def test_the_ads_only_confirmed_check_counts_the_order_type_the_gateway_counts(monkeypatch):
    """The ads-only "confirmed" refusal reads the same effective order type as the
    ``order_type_not_allowed`` check: a dataset whose posted value is ignored is never refused for
    it, even if it is also listed as ads-only."""
    monkeypatch.setattr(
        gateway, "ADS_ONLY_DATASETS", gateway.ADS_ONLY_DATASETS | {"ads_keyword_settings"}
    )
    spec = svc.dataset_spec("shopee", "ads_keyword_settings")
    assert spec is not None
    body = _body("ads_keyword_settings.body.json").model_copy(update={"order_type": "confirmed"})
    rows = gateway.validate_rows(spec, body, R0_NOW)
    assert len(rows) == 2


@pytest.mark.parametrize("dataset", ["ads_keyword_daily", "ads_campaign_daily"])
async def test_an_ads_report_still_refuses_confirmed(session, dataset):
    """The D-2 rule stays for the ads reports that carry an order type."""
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    body = _body(f"{dataset}.body.json").model_copy(update={"order_type": "confirmed"})
    with pytest.raises(IngestRejected) as refused:
        await svc.ingest(
            session,
            shop_id=shop.id,
            platform="shopee",
            dataset=dataset,
            body=body,
            token_id=None,
            now=R0_NOW,
        )
    assert refused.value.code == "ads_order_type_confirmed"
