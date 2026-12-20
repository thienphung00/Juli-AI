"""SAPI-C1 A14 (part): the three-app registry (spec v3 §3, §6.1 invariants, §6.7, D529).

One backend service, three Open Platform apps. A call is always made with the app that owns the
endpoint's module: ``ads.*`` only via ``ads``, ``ams.*`` only via ``ams``, everything else via
``erp``. The registry refuses any other pairing. Partner ids and keys come from env only.
"""

from __future__ import annotations

import pytest

from juli_backend.integrations.shopee.apps import (
    APPS,
    REGISTRY,
    api_base_url,
    app_for_path,
    authorize_host,
    credentials_from_env,
    ensure_app_owns,
    module_of,
)
from juli_backend.integrations.shopee.errors import ShopeeModuleNotOwnedError

#: (path, the owning app) -- table-driven per A14
OWNERSHIP = [
    ("/api/v2/ads/get_total_balance", "ads"),
    ("/api/v2/ads/get_all_cpc_ads_daily_performance", "ads"),
    ("/api/v2/ams/get_shop_suggested_rate", "ams"),
    ("/api/v2/ams/get_shop_performance", "ams"),
    ("/api/v2/shop/get_shop_info", "erp"),
    ("/api/v2/product/get_item_list", "erp"),
    ("/api/v2/order/get_order_list", "erp"),
    ("/api/v2/discount/add_discount", "erp"),
    ("/api/v2/payment/get_escrow_list", "erp"),
]


def test_the_registry_holds_exactly_the_three_apps():
    assert APPS == ("erp", "ads", "ams")
    assert set(REGISTRY) == set(APPS)


@pytest.mark.parametrize("path, owner", OWNERSHIP)
def test_each_module_is_owned_by_exactly_one_app(path, owner):
    assert app_for_path(path) == owner
    ensure_app_owns(owner, path)  # does not raise
    for other in APPS:
        if other == owner:
            continue
        with pytest.raises(ShopeeModuleNotOwnedError):
            ensure_app_owns(other, path)


def test_module_of_reads_the_v2_path():
    assert module_of("/api/v2/ads/get_total_balance") == "ads"
    with pytest.raises(ValueError):
        module_of("/not/a/shopee/path")


def test_an_unknown_app_is_refused():
    with pytest.raises(ShopeeModuleNotOwnedError) as excinfo:
        ensure_app_owns("tiktok", "/api/v2/shop/get_shop_info")
    assert str(excinfo.value) == "unknown Shopee app 'tiktok'"


ENV = {
    "erp": ("SHOPEE_TEST_PARTNER_ID", "SHOPEE_TEST_PARTNER_KEY"),
    "ads": ("SHOPEE_TEST_ADS_PARTNER_ID", "SHOPEE_TEST_ADS_PARTNER_KEY"),
    "ams": ("SHOPEE_TEST_AMS_PARTNER_ID", "SHOPEE_TEST_AMS_PARTNER_KEY"),
}


@pytest.mark.parametrize("app", APPS)
def test_each_app_reads_its_own_partner_env(app, monkeypatch):
    for names in ENV.values():
        for name in names:
            monkeypatch.delenv(name, raising=False)
    id_name, key_name = ENV[app]
    assert REGISTRY[app].partner_id_env == id_name
    assert REGISTRY[app].partner_key_env == key_name
    assert credentials_from_env(app, "sandbox") is None
    monkeypatch.setenv(id_name, "1000001")
    monkeypatch.setenv(key_name, "k-" + app)
    creds = credentials_from_env(app, "sandbox")
    assert creds is not None and creds.partner_id == 1000001 and creds.partner_key == "k-" + app
    # the key never shows in a repr (logs, tracebacks)
    assert "k-" + app not in repr(creds)
    for other in APPS:
        if other != app:
            assert credentials_from_env(other, "sandbox") is None


def test_live_has_no_partner_names_yet(monkeypatch):
    monkeypatch.setenv("SHOPEE_TEST_PARTNER_ID", "1000001")
    monkeypatch.setenv("SHOPEE_TEST_PARTNER_KEY", "k")
    assert credentials_from_env("erp", "live") is None


def test_hosts_per_environment(monkeypatch):
    monkeypatch.delenv("SHOPEE_TEST_API_BASE_URL", raising=False)
    assert authorize_host("sandbox") == "https://open.sandbox.test-stable.shopee.com"
    assert authorize_host("live") == "https://open.shopee.com"
    assert api_base_url("sandbox") == "https://openplatform.sandbox.test-stable.shopee.sg"
    assert api_base_url("live") == "https://partner.shopeemobile.com"
    monkeypatch.setenv("SHOPEE_TEST_API_BASE_URL", "https://sandbox.example.test/")
    assert api_base_url("sandbox") == "https://sandbox.example.test"
