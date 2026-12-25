"""GAP-window-post-skips-rebuild (F4, Q248): a beat restarts chains stranded behind a dead lock.

Stopping the workers mid-chain leaves the shop's armed lock set (1 h TTL). A post meanwhile only
queues into ``shop_chain:pending:<shop>:<platform>``, and nothing rebuilt the day until the
nightly catch-up. The beat scans the pending lists (SCAN, never KEYS) every 10 minutes and, for a
non-empty list whose armed lock is gone, starts the catch-up through ``start_or_queue``.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import pytest
from celery.schedules import crontab

from juli_backend.jobs.celery_app import celery_app
from juli_backend.jobs.tasks import shop_chain as chain_tasks

SHOP_A, SHOP_B, SHOP_C = (str(uuid.uuid4()) for _ in range(3))


class ScanRedis:
    """The Redis calls the stranded scan and ``start_or_queue`` make; ``keys`` is forbidden."""

    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.keys_: dict[str, str] = {}
        self.scans: list[str] = []

    def scan_iter(self, match: str = "*", count: int | None = None):
        self.scans.append(match)
        prefix = match.rstrip("*")
        yield from (k.encode() for k in [*self.lists, *self.keys_] if k.startswith(prefix))

    def keys(self, *_a: Any, **_k: Any):
        raise AssertionError("KEYS blocks Redis: use SCAN")

    def ttl(self, key):
        return 1800

    def llen(self, key):
        key = key.decode() if isinstance(key, bytes) else key  # real Redis takes either
        return len(self.lists.get(key, []))

    def exists(self, key):
        return int(key in self.keys_)

    def rpush(self, key, *values):
        self.lists.setdefault(key, []).extend(values)

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.keys_:
            return None
        self.keys_[key] = value
        return True

    def delete(self, key):
        found = key in self.keys_
        self.keys_.pop(key, None)
        return int(found)


@pytest.fixture
def redis(monkeypatch) -> ScanRedis:
    fake = ScanRedis()
    monkeypatch.setattr(chain_tasks, "_redis", lambda: fake)
    return fake


@pytest.fixture
def started(monkeypatch) -> list[dict[str, Any]]:
    got: list[dict[str, Any]] = []
    monkeypatch.setattr(chain_tasks, "start_chain", got.append)
    return got


def test_a_pending_list_with_an_expired_lock_is_restarted_as_a_catchup(redis, started, caplog):
    redis.lists[chain_tasks.pending_key(SHOP_A, "shopee")] = ["{}"]
    with caplog.at_level(logging.INFO, logger=chain_tasks.__name__):
        counts = chain_tasks.shop_chain_restart_stranded()

    assert counts == {"started": 1}
    assert [(c["shop_id"], c["platform"], c["mode"]) for c in started] == [
        (SHOP_A, "shopee", "catchup")
    ]
    assert redis.exists(chain_tasks.armed_key(SHOP_A, "shopee")) == 1  # the chain holds the lock
    messages = [r.message for r in caplog.records]
    assert "shop_chain_stranded_restarted" in messages
    assert "shop_chain_stranded_scan" in messages
    assert redis.scans == ["shop_chain:pending:*"]


def test_a_pending_list_with_a_live_lock_is_left_alone(redis, started):
    redis.lists[chain_tasks.pending_key(SHOP_A, "shopee")] = ["{}"]
    redis.keys_[chain_tasks.armed_key(SHOP_A, "shopee")] = "1"

    counts = chain_tasks.shop_chain_restart_stranded()

    assert counts == {}
    assert started == []


def test_an_empty_pending_list_is_left_alone(redis, started):
    redis.lists[chain_tasks.pending_key(SHOP_A, "shopee")] = []

    counts = chain_tasks.shop_chain_restart_stranded()

    assert counts == {}
    assert started == []
    assert redis.exists(chain_tasks.armed_key(SHOP_A, "shopee")) == 0


def test_each_shop_and_platform_is_judged_on_its_own_lock(redis, started):
    redis.lists[chain_tasks.pending_key(SHOP_A, "shopee")] = ["{}"]
    redis.lists[chain_tasks.pending_key(SHOP_B, "tiktok")] = ["{}", "{}"]
    redis.lists[chain_tasks.pending_key(SHOP_C, "shopee")] = ["{}"]
    redis.keys_[chain_tasks.armed_key(SHOP_C, "shopee")] = "1"

    counts = chain_tasks.shop_chain_restart_stranded()

    assert counts == {"started": 2}
    assert sorted((c["shop_id"], c["platform"]) for c in started) == sorted(
        [(SHOP_A, "shopee"), (SHOP_B, "tiktok")]
    )


def test_without_redis_the_beat_does_nothing(monkeypatch, started):
    monkeypatch.setattr(chain_tasks, "_redis", lambda: None)

    assert chain_tasks.shop_chain_restart_stranded() == {}
    assert started == []


def test_the_beat_entry_fires_every_ten_minutes():
    entry = celery_app.conf.beat_schedule["shop-chain-restart-stranded"]
    assert entry["task"] == "juli_backend.shop_chain_restart_stranded"
    assert entry["schedule"] == crontab(minute="*/10")


def test_the_runbooks_owner_command_runs_the_same_catchup(redis, started, capsys):
    """The one command in ``t5-maintenance-window.md`` (extracted, not retyped) against the fake."""
    import re
    from pathlib import Path

    text = (
        Path(__file__).resolve().parents[2] / "docs/runbooks/t5-maintenance-window.md"
    ).read_text(encoding="utf-8")
    line = next(ln for ln in text.splitlines() if ln.startswith('ssh juli-vps "set -a'))
    code = re.search(r'-c \\"(.*)\\""$', line).group(1).replace("\\\\n", "\\n")
    redis.lists[chain_tasks.pending_key(SHOP_A, "shopee")] = ["{}"]
    redis.lists[chain_tasks.pending_key(SHOP_B, "shopee")] = ["{}"]
    redis.keys_[chain_tasks.armed_key(SHOP_B, "shopee")] = "1"

    exec(code, {})

    out = capsys.readouterr().out
    assert f"('{SHOP_A}', 'shopee', 'started')" in out
    assert f"('{SHOP_B}', 'shopee', 'locked, ttl 1800')" in out
    assert [c["shop_id"] for c in started] == [SHOP_A]
