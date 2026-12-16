"""The deferred tail's parent, read from the tree (one source for every migration test).

``deferred/101_write_mode_backfill`` (then ``074``) is re-parented onto whatever ``versions/``
head is current (P53, D62, P61-F). A test that pins the head as a string breaks on every new
migration; these read it from alembic instead.
"""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def versions_head() -> str:
    """The single ``versions/`` head (not always the highest file number)."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    heads = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini"))).get_heads()
    assert len(heads) == 1, f"versions/ must have exactly one head, found {heads!r}"
    return heads[0]


def deferred_tail_down_revision() -> str:
    """The ``down_revision`` line ``deferred/101`` must carry: the current head."""
    return f'down_revision: str | None = "{versions_head()}"'
