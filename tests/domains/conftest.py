"""Fixtures for tests/domains/<name>/: the same ones tests/unit has.

The tests here were unit tests before a domain move (split Phase 2), and the gate runs this root
beside tests/unit; ``test_domains_conftest_parity`` keeps the list below equal to tests/unit's.
"""

from tests.unit.conftest import (
    _no_live_vendor_identity_lookup,
    anyio_backend,
    app,
    auth_client,
    bind_agent_abuse_limit_gate_for_unit_tests,
    bind_celery_dispatchers_for_unit_tests,
    engine,
    other_user_id,
    reset_action_card_refresh_cooldown_gate_for_unit_tests,
    reset_shared_redis_clients_for_unit_tests,
    session,
    shop,
    tenant,
    token_encryption_key,
    ungated_profit,
    user_id,
)

__all__ = [
    "_no_live_vendor_identity_lookup",
    "anyio_backend",
    "app",
    "auth_client",
    "bind_agent_abuse_limit_gate_for_unit_tests",
    "bind_celery_dispatchers_for_unit_tests",
    "engine",
    "other_user_id",
    "reset_action_card_refresh_cooldown_gate_for_unit_tests",
    "reset_shared_redis_clients_for_unit_tests",
    "session",
    "shop",
    "tenant",
    "token_encryption_key",
    "ungated_profit",
    "user_id",
]
