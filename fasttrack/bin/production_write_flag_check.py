#!/usr/bin/env python3
"""fasttrack/bin/production_write_flag_check.py

Post-deploy (ETL-B15 rulings 2026-12-28 (3) and (4)): the live API's production write flag must
equal the EXPECTED value, the GitHub repo variable ``EXPECT_PRODUCTION_WRITE_ENABLED`` (a
variable, not a secret). Unset or empty means false; "true"/"1"/"yes" (any case, stripped) mean
true, the same parse as ``core/config/runtime.is_production_write_enabled``. A mismatch in
either direction fails.

Two commands:

``check [--expect X] < journal-text``
    The API logs one line at boot (``jobs/agent_runtime_boot.log_production_write_flag``). The
    API's JSON formatter writes it as ``{"event": "production_write_flag", "enabled": false, ...}``
    (the ``extra`` event replaces the formatted message, so ``enabled=...`` is not in the text);
    a process without JSON logging writes ``production_write_flag enabled=true|false``. Both
    forms are read. Decides on the LAST such line, the live
    process's boot. Prints ONE line starting ``PRODUCTION_WRITE_FLAG``. Exit 0 when it equals the
    expected value, 1 on a mismatch (``expected X, boot line says Y``), 2 when no boot line was
    found (the check could not run: not a pass). ``check`` is the default command.

``select --upstream <api-upstream.conf> --active "<unit> <unit> ..."``
    Picks the LIVE blue/green unit the same way ``infra/scripts/deploy.sh`` does
    (``live_port_of api``): the first ``server 127.0.0.1:<port>;`` in nginx's api upstream file.
    The live unit is ``juli-api-candidate-<port>.service`` when active. After a VPS reboot the
    transient candidates are gone and the durable ``juli-api.service`` serves (deploy.sh
    ``write_runtime_env``), so that is read when the candidate is not active. Anything else exits
    2 with a named reason rather than guessing another candidate.

Why the journal and not ``/health``: ``/health`` is public and unauthenticated, and whether Juli
can write to sellers' shops is not something to publish there.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable

_LINE = re.compile(r"production_write_flag enabled=(true|false)\b")
_EVENT = "production_write_flag"
# deploy.sh live_port_of: awk match(/server[[:space:]]+127\.0\.0\.1:[0-9]+;/), first match.
_UPSTREAM_SERVER = re.compile(r"server\s+127\.0\.0\.1:([0-9]+);")
_UNIT_PREFIX = "juli-api-candidate-"
_DURABLE_UNIT = "juli-api.service"
_PREFIX = "PRODUCTION_WRITE_FLAG"


def parse_expected(raw: str | None) -> bool:
    """The runtime.py parse: only true/1/yes (stripped, any case) are true."""
    return (raw or "").strip().lower() in ("true", "1", "yes")


def _json_reading(line: str) -> str | None:
    """The JSON form: event ``production_write_flag`` and ``enabled`` a real boolean."""
    start = line.find("{")
    if start < 0:
        return None
    try:
        record = json.loads(line[start:])
    except ValueError:
        return None
    if not isinstance(record, dict) or record.get("event") != _EVENT:
        return None
    enabled = record.get("enabled")
    if not isinstance(enabled, bool):
        return None
    return "true" if enabled else "false"


def reading_of(line: str) -> str | None:
    match = _LINE.search(line)
    if match:
        return match.group(1)
    return _json_reading(line)


def last_reading(lines: Iterable[str]) -> str | None:
    found = None
    for line in lines:
        reading = reading_of(line)
        if reading is not None:
            found = reading
    return found


def decide(lines: Iterable[str], *, expected: bool) -> int:
    reading = last_reading(lines)
    if reading is None:
        return 2
    return 0 if (reading == "true") is expected else 1


def select_live_unit(upstream_text: str, active_units: Iterable[str]) -> str:
    """The unit serving the port nginx's api upstream points at; LookupError otherwise."""
    match = _UPSTREAM_SERVER.search(upstream_text)
    if match is None:
        raise LookupError("no-live-port")
    unit = f"{_UNIT_PREFIX}{match.group(1)}.service"
    active = {u if u.endswith(".service") else f"{u}.service" for u in active_units}
    if unit in active:
        return unit
    if _DURABLE_UNIT in active:
        return _DURABLE_UNIT
    raise LookupError("live-unit-not-active")


def _check(expected_raw: str | None, text: str) -> int:
    expected = "true" if parse_expected(expected_raw) else "false"
    lines = text.splitlines()
    reading = last_reading(lines)
    code = decide(lines, expected=expected == "true")
    if code == 2:
        print(f"{_PREFIX} enabled=unknown expected={expected} error=no-boot-line")
    elif code == 1:
        print(
            f"{_PREFIX} enabled={reading} expected={expected} "
            f"MISMATCH: expected {expected}, boot line says {reading}"
        )
    else:
        print(f"{_PREFIX} enabled={reading} expected={expected}")
    return code


def _select(upstream_path: str, active: str) -> int:
    try:
        with open(upstream_path, encoding="utf-8") as handle:
            upstream_text = handle.read()
    except OSError:
        print(f"{_PREFIX} error=no-api-upstream")
        return 2
    try:
        print(select_live_unit(upstream_text, active.split()))
    except LookupError as exc:
        print(f"{_PREFIX} error={exc.args[0]}")
        return 2
    return 0


def main(argv: list[str] | None = None, *, stdin_text: str | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in ("check", "select"):
        args.insert(0, "check")
    parser = argparse.ArgumentParser(prog="production_write_flag_check.py")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    check.add_argument("--expect", default=None)
    select = commands.add_parser("select")
    select.add_argument("--upstream", required=True)
    select.add_argument("--active", default="")
    parsed = parser.parse_args(args)
    if parsed.command == "select":
        return _select(parsed.upstream, parsed.active)
    text = sys.stdin.read() if stdin_text is None else stdin_text
    return _check(parsed.expect, text)


if __name__ == "__main__":
    sys.exit(main())
