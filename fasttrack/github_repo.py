"""The GitHub repo (owner/name) the pipeline tools talk to.

One resolver for state.py, gate_status.py and bin/update_test_durations.py, so each can run in a
split repo. Order: explicit argument (``--repo``), env ``JULI_GITHUB_REPO``, env
``GITHUB_REPOSITORY``, then DEFAULT_REPO. Stdlib only.
"""

from __future__ import annotations

import os
import re

DEFAULT_REPO = "thienphung00/Juli-AI"
_VALID = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def resolve_repo(arg: str | None = None) -> str:
    """Return the validated owner/name; raise ValueError naming the source when it is malformed."""
    for source, value in (
        ("--repo", arg),
        ("JULI_GITHUB_REPO", os.environ.get("JULI_GITHUB_REPO")),
        ("GITHUB_REPOSITORY", os.environ.get("GITHUB_REPOSITORY")),
    ):
        if value:
            if not _VALID.fullmatch(value):
                raise ValueError(f"{source}={value!r} is not a GitHub repo as owner/name")
            return value
    return DEFAULT_REPO
