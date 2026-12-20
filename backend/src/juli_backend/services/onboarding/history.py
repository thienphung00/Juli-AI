"""History-window settings shared by the ingestion walk and the onboarding status (P17, D25.12).

- No look-back cap (ETL-B17, D500, owner 2026-12-17): the history walk goes back until
  TikTok refuses a window as out of range for every dataset (``28001022``-class refusal,
  halved down to the exact day) or answers nothing for 60 days in a row. The old
  ``SHOP_HISTORY_MAX_LOOKBACK_DAYS`` (180) is gone; setting it changes nothing.
- ``HISTORY_TARGET_DAYS`` (180) is only the onboarding strip's progress target (how many days
  count as "history ready" on the status screen), never a limit on what is read.
- ``SHOP_HISTORY_CONNECT_DAYS`` (90, P101 W2; was 60): the history chain right after connect
  stops once this many days exist; the rest is the nightly extension.
- ``SHOP_HISTORY_NIGHTLY_CHUNKS`` (2) × ``SHOP_HISTORY_NIGHTLY_CHUNK_DAYS`` (15):
  what one nightly run reads.
"""

from __future__ import annotations

import os

CONNECT_DAYS_ENV = "SHOP_HISTORY_CONNECT_DAYS"
NIGHTLY_CHUNKS_ENV = "SHOP_HISTORY_NIGHTLY_CHUNKS"
NIGHTLY_CHUNK_DAYS_ENV = "SHOP_HISTORY_NIGHTLY_CHUNK_DAYS"

#: The onboarding status's progress target (D25.12), not a read limit (ETL-B17).
HISTORY_TARGET_DAYS = 180
#: P101 W2 (owner Q1, 2026-11-19): 90 days on connect (was 60, D25.12).
DEFAULT_CONNECT_DAYS = 90
DEFAULT_NIGHTLY_CHUNKS = 2
DEFAULT_NIGHTLY_CHUNK_DAYS = 15


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, value)


def history_target_days() -> int:
    return HISTORY_TARGET_DAYS


def connect_days() -> int:
    return _env_int(CONNECT_DAYS_ENV, DEFAULT_CONNECT_DAYS)


def nightly_chunks() -> int:
    return _env_int(NIGHTLY_CHUNKS_ENV, DEFAULT_NIGHTLY_CHUNKS)


def nightly_chunk_days() -> int:
    return _env_int(NIGHTLY_CHUNK_DAYS_ENV, DEFAULT_NIGHTLY_CHUNK_DAYS)


__all__ = [
    "CONNECT_DAYS_ENV",
    "HISTORY_TARGET_DAYS",
    "NIGHTLY_CHUNKS_ENV",
    "NIGHTLY_CHUNK_DAYS_ENV",
    "connect_days",
    "history_target_days",
    "nightly_chunk_days",
    "nightly_chunks",
]
