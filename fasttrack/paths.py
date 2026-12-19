"""Where the pipeline tools keep their output and caches: one setting, `JULI_WORK_DIR`.

Default `~/Juli-AI-v2/work`. Tool caches live in `$JULI_WORK_DIR/_tools/<name>`; per-batch
output lives in `$JULI_WORK_DIR/<batch>/` (`evidence/`, `live/`). Spec: G-1217-workspace C5.
"""

from __future__ import annotations

import os
from pathlib import Path


def work_dir() -> Path:
    env = os.environ.get("JULI_WORK_DIR")
    return Path(env).expanduser() if env else Path.home() / "Juli-AI-v2" / "work"


def tool_dir(name: str) -> Path:
    return work_dir() / "_tools" / name


def batch_dir(batch: str) -> Path:
    return work_dir() / batch.removeprefix("fasttrack/")


# legacy: remove after C5b (T5) moves fasttrack-notes/
LEGACY_CAPTURES_DIR = Path.home() / "Juli-AI-v2" / "fasttrack-notes" / "captures"  # legacy
