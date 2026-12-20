"""The Shopee connect facade: what the connect route and the grant jobs need from Shopee.

``api/routes/auth_shopee.py`` and ``workers/tasks/shopee_*`` import this package, never
``juli_backend.integrations.shopee``: the import contract (``.importlinter.toml``) has no
``workers -> integrations`` edge and caps a cross-package import at depth 2. This package adds
no behaviour; it re-exports the integration's objects so there is nothing to drift.
"""

from juli_backend.integrations.shopee import (
    APPS,
    DEFAULT_ENVIRONMENT,
    REGISTRY,
    ShopeeError,
    credentials_from_env,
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
