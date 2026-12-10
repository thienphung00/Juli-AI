#!/usr/bin/env python3
"""Daily Anthropic key check for the Chat tool loop (K1).

Two checks, both free:
  1. POST /v1/messages/count_tokens with the live Chat key. A 401 means the
     key is rejected (count_tokens is not billed).
  2. GET /v1/organizations/api_keys with an Admin key, to read the Chat key's
     ``status`` and ``expires_at``. Warn at 14 and 3 days, and when the key is
     inactive or already expired.

Alerts go out through an injected ``send`` callable (email in production).
No timer, no secrets in the repo: keys come from the environment. All I/O is
injected so the unit tests run on fakes only.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

API = "https://api.anthropic.com"
VERSION = "2023-06-01"
WARN_DAYS = (14, 3)
# Shortest valid probe; count_tokens is free and sends no completion.
PROBE_MODEL = "claude-haiku-4-5"

# http(method, url, headers, body) -> (status, parsed json or {})
Http = Callable[[str, str, dict[str, str], dict[str, Any] | None], tuple[int, dict[str, Any]]]
Send = Callable[[str, str], None]


@dataclass(frozen=True)
class Finding:
    kind: str  # rejected | inactive | expired | expiring_14 | expiring_3 | unreachable
    detail: str


def urllib_http(
    method: str, url: str, headers: dict[str, str], body: dict[str, Any] | None
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {}


def check_live_key(http: Http, key: str) -> Finding | None:
    headers = {"x-api-key": key, "anthropic-version": VERSION, "content-type": "application/json"}
    body = {"model": PROBE_MODEL, "messages": [{"role": "user", "content": "ping"}]}
    status, payload = http("POST", f"{API}/v1/messages/count_tokens", headers, body)
    if status == 401:
        return Finding("rejected", "count_tokens answered 401: the Chat key is rejected")
    if status != 200 or "input_tokens" not in payload:
        return Finding("unreachable", f"count_tokens answered {status}")
    return None


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(UTC)


def check_expiry(http: Http, admin_key: str, key_id: str, now: datetime) -> list[Finding]:
    headers = {"x-api-key": admin_key, "anthropic-version": VERSION}
    found: list[Finding] = []
    after: str | None = None
    while True:
        url = f"{API}/v1/organizations/api_keys?limit=100"
        if after:
            url += f"&after_id={after}"
        status, page = http("GET", url, headers, None)
        if status != 200:
            return [Finding("unreachable", f"api_keys list answered {status}")]
        for row in page.get("data", []):
            if row.get("id") == key_id:
                return _row_findings(row, now)
        if not page.get("has_more"):
            break
        after = page.get("last_id")
        if not after:
            break
    found.append(Finding("unreachable", f"key {key_id} is not in the organization key list"))
    return found


def _row_findings(row: dict[str, Any], now: datetime) -> list[Finding]:
    out: list[Finding] = []
    if row.get("status") not in (None, "active"):
        out.append(Finding("inactive", f"key status is {row.get('status')}"))
    exp = row.get("expires_at")
    if exp:
        days = (_parse(exp) - now).total_seconds() / 86400
        if days <= 0:
            out.append(Finding("expired", f"key expired at {exp}"))
        elif days <= WARN_DAYS[1]:
            out.append(Finding("expiring_3", f"key expires in {days:.1f} days ({exp})"))
        elif days <= WARN_DAYS[0]:
            out.append(Finding("expiring_14", f"key expires in {days:.1f} days ({exp})"))
    return out


def run(
    http: Http,
    send: Send,
    *,
    live_key: str,
    admin_key: str | None,
    key_id: str | None,
    now: datetime,
) -> list[Finding]:
    findings: list[Finding] = []
    first = check_live_key(http, live_key)
    if first:
        findings.append(first)
    if admin_key and key_id:
        findings.extend(check_expiry(http, admin_key, key_id, now))
    if findings:
        body = "\n".join(f"- {f.kind}: {f.detail}" for f in findings)
        send("Juli Chat: Anthropic key needs attention", body)
    return findings


def smtp_send(subject: str, body: str) -> None:  # pragma: no cover - production wiring
    import smtplib
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = (
        subject,
        os.environ["KEYCHECK_FROM"],
        os.environ["KEYCHECK_TO"],
    )
    msg.set_content(body)
    with smtplib.SMTP_SSL(os.environ["KEYCHECK_SMTP_HOST"], 465) as s:
        s.login(os.environ["KEYCHECK_SMTP_USER"], os.environ["KEYCHECK_SMTP_PASSWORD"])
        s.send_message(msg)


def main() -> int:  # pragma: no cover - production wiring
    findings = run(
        urllib_http,
        smtp_send,
        live_key=os.environ["ANTHROPIC_CHAT_API_KEY"],
        admin_key=os.environ.get("ANTHROPIC_ADMIN_KEY"),
        key_id=os.environ.get("ANTHROPIC_CHAT_KEY_ID"),
        now=datetime.now(UTC),
    )
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
