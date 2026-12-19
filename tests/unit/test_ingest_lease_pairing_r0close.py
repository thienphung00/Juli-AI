"""R0-lease-stale-token (ETL-R0 close): pairing a new token releases the shop's D417 read lease.

LIVE 2026-12-16: a fresh Connector install paired a new token (a new install id, so nothing was
superseded) while the old install's token still held the day's read lease; every press of the new
install got ``skip_reads`` until 3 h of silence or the GMT+7 day roll. A pairing is the seller's own
act on the computer they want to read from, so it frees the day: the next asker takes it.
Synthetic values only; SQLite here (the lease row update is plain SQL).
"""

from __future__ import annotations

from datetime import UTC, timedelta

from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.support import read_lease_scenarios as sc
from tests.unit.test_ingest_pairing_r7 import INSTALL_A, INSTALL_B, _pair, _shop


async def test_a_new_pairing_releases_the_old_tokens_read_lease(session):
    set_ingest_rate_gate(InMemoryRateGate())
    try:
        _, shop = await _shop(session)
        now = sc.NOW.replace(tzinfo=None)
        old = await _pair(session, shop, INSTALL_A, now - timedelta(hours=8))
        held = await sc.ask(session, shop.id, old.token_id, now=sc.NOW - timedelta(minutes=5))
        assert held is not None and held.reads and held.holder == old.token_id

        new = await _pair(session, shop, INSTALL_B, now)
        lease = await sc.ask(session, shop.id, new.token_id, now=sc.NOW + timedelta(minutes=1))
        assert lease is not None
        assert lease.reads and lease.holder == new.token_id
    finally:
        set_ingest_rate_gate(None)


async def test_a_pairing_on_a_free_day_changes_nothing(session):
    set_ingest_rate_gate(InMemoryRateGate())
    try:
        _, shop = await _shop(session)
        new = await _pair(session, shop, INSTALL_B, sc.NOW.replace(tzinfo=None))
        lease = await sc.ask(session, shop.id, new.token_id, now=sc.NOW.astimezone(UTC))
        assert lease is not None and lease.reads and lease.holder == new.token_id
    finally:
        set_ingest_rate_gate(None)
