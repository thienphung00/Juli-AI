"""Where an exception came from, as text that carries no client value.

Some log formatters drop ``extra``, so a failure line must say in its message what failed and
where. ``describe`` returns ``type=<ExceptionType> at <file>:<line> in <function> <- ...`` from the
traceback's frames inside ``juli_backend`` (innermost first). It never reads the exception's
args or ``str()``: those can hold client values (owner rule: type only, never values).
"""

from __future__ import annotations

import os
import traceback

PACKAGE = "juli_backend"
MAX_FRAMES = 6


def _ours(filename: str) -> str | None:
    """``shopee_recommendations/stale.py`` for a file inside the package, else None."""
    parts = filename.replace("\\", "/").split("/")
    if PACKAGE not in parts:
        return None
    rest = parts[len(parts) - parts[::-1].index(PACKAGE) :]
    tail = rest[-2:] if len(rest) >= 2 else rest
    return "/".join(tail) or os.path.basename(filename)


def frames(exc: BaseException, limit: int = MAX_FRAMES) -> list[str]:
    """The last ``limit`` package frames of ``exc``'s traceback, innermost first."""
    out: list[str] = []
    for fr in reversed(traceback.extract_tb(exc.__traceback__)):
        where = _ours(fr.filename)
        if where is None:
            continue
        out.append(f"{where}:{fr.lineno} in {fr.name}")
        if len(out) >= limit:
            break
    return out


def describe(exc: BaseException, limit: int = MAX_FRAMES) -> str:
    """``type=StatementError at shopee_recommendations/stale.py:212 in _regen <- ...``."""
    where = frames(exc, limit)
    head = f"type={type(exc).__name__}"
    return f"{head} at {' <- '.join(where)}" if where else head


__all__ = ["describe", "frames"]
