"""The three-app registry: one backend service, three Shopee Open Platform apps (D529).

``erp`` (ERP System, required), ``ads`` (Ads Service), ``ams`` (Affiliate Marketing Solution).
Each app has its own partner id and key, read from env only (spec v3 §6.7). A call is always
made with the app that owns the endpoint's module: ``ads.*`` -> ``ads``, ``ams.*`` -> ``ams``,
everything else -> ``erp``.

Only the test (sandbox) secret names exist today; live names arrive with each app's Go Live,
so ``credentials_from_env(app, "live")`` answers ``None`` until then.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from juli_backend.integrations.shopee.errors import ShopeeModuleNotOwnedError

APPS: tuple[str, ...] = ("erp", "ads", "ams")
ENVIRONMENTS: tuple[str, ...] = ("sandbox", "live")
#: the environment every grant is made in until Go Live (only test partner ids exist)
DEFAULT_ENVIRONMENT = "sandbox"

_AUTHORIZE_HOSTS = {
    "sandbox": "https://open.sandbox.test-stable.shopee.com",
    "live": "https://open.shopee.com",
}
_API_HOSTS = {
    "sandbox": "https://openplatform.sandbox.test-stable.shopee.sg",
    "live": "https://partner.shopeemobile.com",
}
SANDBOX_API_BASE_URL_ENV = "SHOPEE_TEST_API_BASE_URL"
_V2_PREFIX = "/api/v2/"


@dataclass(frozen=True)
class ShopeeApp:
    name: str
    label_vi: str
    partner_id_env: str
    partner_key_env: str
    #: the modules this app owns; ``None`` = every module no other app owns (``erp``)
    modules: frozenset[str] | None
    required: bool


REGISTRY: dict[str, ShopeeApp] = {
    "erp": ShopeeApp(
        "erp", "Cửa hàng", "SHOPEE_TEST_PARTNER_ID", "SHOPEE_TEST_PARTNER_KEY", None, True
    ),
    "ads": ShopeeApp(
        "ads",
        "Quảng cáo",
        "SHOPEE_TEST_ADS_PARTNER_ID",
        "SHOPEE_TEST_ADS_PARTNER_KEY",
        frozenset({"ads"}),
        False,
    ),
    "ams": ShopeeApp(
        "ams",
        "Tiếp thị liên kết",
        "SHOPEE_TEST_AMS_PARTNER_ID",
        "SHOPEE_TEST_AMS_PARTNER_KEY",
        frozenset({"ams"}),
        False,
    ),
}

_OWNED_ELSEWHERE = frozenset().union(*(a.modules for a in REGISTRY.values() if a.modules))


@dataclass(frozen=True)
class ShopeeAppCredentials:
    partner_id: int
    partner_key: str = field(repr=False)


def module_of(path: str) -> str:
    """``/api/v2/<module>/<name>`` -> ``<module>``."""
    if not path.startswith(_V2_PREFIX):
        raise ValueError("not a Shopee v2 API path")
    module = path[len(_V2_PREFIX) :].split("/", 1)[0]
    if not module:
        raise ValueError("not a Shopee v2 API path")
    return module


def app_for_path(path: str) -> str:
    module = module_of(path)
    for app in REGISTRY.values():
        if app.modules is not None and module in app.modules:
            return app.name
    return "erp"


def ensure_app_owns(app: str, path: str) -> None:
    """Refuse ``path`` unless ``app`` owns its module (spec v3 §6.1 invariants)."""
    if app not in REGISTRY:
        raise ShopeeModuleNotOwnedError(f"unknown Shopee app {app!r}")
    if app_for_path(path) != app:
        raise ShopeeModuleNotOwnedError(
            f"module {module_of(path)!r} is not owned by Shopee app {app!r}"
        )


def credentials_from_env(app: str, environment: str) -> ShopeeAppCredentials | None:
    """The app's partner id and key from env; ``None`` when unset (the app is off)."""
    if environment != "sandbox" or app not in REGISTRY:
        return None
    spec = REGISTRY[app]
    raw_id = os.environ.get(spec.partner_id_env, "").strip()
    key = os.environ.get(spec.partner_key_env, "").strip()
    if not raw_id or not key:
        return None
    try:
        partner_id = int(raw_id)
    except ValueError:
        return None
    return ShopeeAppCredentials(partner_id=partner_id, partner_key=key)


def authorize_host(environment: str) -> str:
    return _AUTHORIZE_HOSTS[environment]


def api_base_url(environment: str) -> str:
    if environment == "sandbox":
        override = os.environ.get(SANDBOX_API_BASE_URL_ENV, "").strip().rstrip("/")
        if override:
            return override
    return _API_HOSTS[environment]
