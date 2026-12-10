"""K1: daily key check, on fakes only (no network, no secrets)."""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "check_anthropic_key", Path(__file__).parents[2] / "infra/scripts/check_anthropic_key.py"
)
assert _SPEC and _SPEC.loader
k = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = k
_SPEC.loader.exec_module(k)

NOW = datetime(2026, 12, 10, tzinfo=UTC)


class FakeHttp:
    def __init__(self, count=(200, {"input_tokens": 8}), keys=None):
        self.count, self.keys, self.calls = count, keys or [], []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if url.endswith("/v1/messages/count_tokens"):
            return self.count
        return 200, {"data": self.keys, "has_more": False}


def _run(http, **kw):
    sent = []
    out = k.run(
        http,
        lambda s, b: sent.append((s, b)),
        live_key="sk-live-xyz",
        admin_key=kw.get("admin", "a"),
        key_id="apikey_1",
        now=NOW,
    )
    return out, sent


def test_healthy_key_sends_nothing():
    row = {
        "id": "apikey_1",
        "status": "active",
        "expires_at": (NOW + timedelta(days=90)).isoformat(),
    }
    out, sent = _run(FakeHttp(keys=[row]))
    assert out == [] and sent == []


def test_401_is_rejected_and_emails():
    out, sent = _run(FakeHttp(count=(401, {})), admin=None)
    assert [f.kind for f in out] == ["rejected"]
    assert len(sent) == 1


def test_expiry_windows_and_inactive():
    def kinds(days, status="active"):
        row = {
            "id": "apikey_1",
            "status": status,
            "expires_at": (NOW + timedelta(days=days)).isoformat(),
        }
        return [f.kind for f in _run(FakeHttp(keys=[row]))[0]]

    assert kinds(10) == ["expiring_14"]
    assert kinds(2) == ["expiring_3"]
    assert kinds(-1) == ["expired"]
    assert kinds(60, "inactive") == ["inactive"]


def test_count_tokens_request_shape_and_no_secret_in_body():
    http = FakeHttp()
    _run(http)
    method, url, headers, body = http.calls[0]
    assert method == "POST" and url.endswith("/v1/messages/count_tokens")
    assert headers["x-api-key"] == "sk-live-xyz" and "model" in body and "sk-live" not in str(body)
