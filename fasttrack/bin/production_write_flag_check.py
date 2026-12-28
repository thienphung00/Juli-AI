#!/usr/bin/env python3
"""fasttrack/bin/production_write_flag_check.py < journal-text

Post-deploy (ETL-B15 ruling 2026-12-28 (3)): the production write flag must read FALSE on the
live API. The API logs one line at boot (``jobs/agent_runtime_boot.log_production_write_flag``):
``production_write_flag enabled=true|false``, plus the JSON extras where JSON logging is on.
This reads journal text on stdin (``journalctl -u <live unit> -o cat``) and decides on the LAST
such line, i.e. the live process's boot.

Why the journal and not ``/health``: ``/health`` is public and unauthenticated, and whether Juli
can write to sellers' shops is not something to publish there; the boot line is already the
process's own statement of what it loaded.

Prints ONE line, ``PRODUCTION_WRITE_FLAG enabled=<false|true|unknown>``. Exit 0 when it reads
false, 1 when true, 2 when no boot line was found (the check could not run: not a pass).
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable

_LINE = re.compile(r"production_write_flag enabled=(true|false)\b")


def last_reading(lines: Iterable[str]) -> str | None:
    found = None
    for line in lines:
        match = _LINE.search(line)
        if match:
            found = match.group(1)
    return found


def decide(lines: Iterable[str]) -> int:
    reading = last_reading(lines)
    if reading is None:
        return 2
    return 0 if reading == "false" else 1


def main(argv: list[str] | None = None, *, stdin_text: str | None = None) -> int:
    text = sys.stdin.read() if stdin_text is None else stdin_text
    lines = text.splitlines()
    reading = last_reading(lines) or "unknown"
    print(f"PRODUCTION_WRITE_FLAG enabled={reading}")
    return decide(lines)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
