"""Shopee Open Platform integration: three apps, one client (spec G-1218-shopee-api v3, D529).

The names below are the package's public surface. Code outside ``integrations`` imports them
from ``juli_backend.integrations.shopee`` (the import contract stops a cross-package import at
depth 2); in practice only ``juli_backend.services.shopee_connect`` does.
"""

from juli_backend.integrations.shopee.apps import (
    APPS,
    DEFAULT_ENVIRONMENT,
    REGISTRY,
    credentials_from_env,
)
from juli_backend.integrations.shopee.errors import ShopeeError
from juli_backend.integrations.shopee.grants import (
    env_auth_for_app,
    open_client,
    probe_ams_terms,
    read_grant_expiry,
)

__all__ = [
    "APPS",
    "DEFAULT_ENVIRONMENT",
    "REGISTRY",
    "ShopeeError",
    "credentials_from_env",
    "env_auth_for_app",
    "open_client",
    "probe_ams_terms",
    "read_grant_expiry",
]
