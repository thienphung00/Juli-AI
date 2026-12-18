"""B10-q110-contract-3h-x (Q110, D401, D417): the Connector contract's hand-over times, pinned to
the constants the backend applies.

- K0 2.4 role table (amended by D401): a primary silent for 3 h hands the day to a computer with
  Seller Centre open and a fresher heartbeat (``read_day_claims.PRIMARY_HANDOFF``); 48 h of
  silence stays the unconditional fallback (``PRIMARY_SILENT``).
- D417 read lease: a holder silent for 3 h passes the day's reads on
  (``read_lease.READ_LEASE_SILENT``).
"""

from __future__ import annotations

from datetime import timedelta

from juli_backend.services.ingest import read_day_claims, read_lease


def test_the_primary_hands_over_after_3_hours_and_48_hours_stays_the_fallback():
    assert timedelta(hours=3) == read_day_claims.PRIMARY_HANDOFF
    assert timedelta(hours=48) == read_day_claims.PRIMARY_SILENT
    assert read_day_claims.PRIMARY_HANDOFF < read_day_claims.PRIMARY_SILENT


def test_the_read_lease_moves_after_the_same_3_hours():
    assert timedelta(hours=3) == read_lease.READ_LEASE_SILENT
    assert read_lease.READ_LEASE_SILENT == read_day_claims.PRIMARY_HANDOFF


def test_the_contract_text_next_to_the_role_table_names_the_3_hour_hand_over():
    source = read_day_claims.__loader__.get_source(read_day_claims.__name__) or ""
    header = source.split("# -- primary and standby", 1)[1].split("TAKEOVER_TIME", 1)[0]
    assert "PRIMARY_HANDOFF" in header and "3 h" in header
    assert "48 h" in header and "fallback" in header
