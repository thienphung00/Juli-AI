"""What the read-only pipeline tools read from prod by default (EG-3).

`dryrun_job.py`, `metric_diff.py` and `shape_probe.py` used to walk every real shop and issue
raw-row queries with no LIMIT. The default is now the sample shop plus ONE real shop, the
tool's own bounded window, and `DEFAULT_ROW_LIMIT` on raw-row queries. `--shop` (repeatable)
picks the shops; `--full` restores every sample and real shop and no LIMIT, and says so.
Shop ids are discovered from the `shops` table at run time and never written in source.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

DEFAULT_ROW_LIMIT = 10_000
#: the kinds a full read covers (the live check's default kinds; sandbox only by `--shop`)
FULL_KINDS = ("sample", "real")
_DISCOVER_SQL = "select id, kind from shops where is_active and kind in ('sample', 'real')"


@dataclass(frozen=True)
class ShopRef:
    """A shop as the dry run's enumerations need it: id and platform, nothing about its owner
    (`services/ops/overview.list_shops` also returns the owner's email; GAP-eg3-listshops)."""

    shop_id: uuid.UUID
    platform: str


async def list_shop_refs(session: Any) -> list[ShopRef]:
    """Every shop's `(id, platform)`: one read of `shops`, the same table and role the shop
    discovery above reads, so it needs no SECURITY DEFINER function and no migration."""
    from sqlalchemy import text

    rows = (await session.execute(text("SELECT id, platform FROM shops ORDER BY id"))).all()
    return [ShopRef(_uuid(r[0]), str(r[1])) for r in rows]


def pick_default_shops(rows: list[dict[str, Any]]) -> list[uuid.UUID]:
    """The sample shop(s), then the first real shop by id (deterministic, so base and head of
    a metric diff read the same shops)."""
    ordered = sorted(rows, key=lambda r: str(r["id"]))
    sample = [r["id"] for r in ordered if r["kind"] == "sample"]
    real = [r["id"] for r in ordered if r["kind"] == "real"]
    return [_uuid(i) for i in [*sample, *real[:1]]]


def pick_full_shops(rows: list[dict[str, Any]]) -> list[uuid.UUID]:
    ordered = sorted(
        (r for r in rows if r["kind"] in FULL_KINDS),
        key=lambda r: (FULL_KINDS.index(r["kind"]), str(r["id"])),
    )
    return [_uuid(r["id"]) for r in ordered]


def _uuid(value: Any) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


async def resolve_shops(
    conn: Any, explicit: list[uuid.UUID], *, full: bool
) -> tuple[list[uuid.UUID], str]:
    """(shops, mode). Explicit shops win and cost no discovery query; otherwise one read of
    `shops`: sample + 1 real, or with `full` every sample and real shop."""
    if explicit:
        return list(explicit), "explicit"
    from sqlalchemy import text

    rows = [dict(r) for r in (await conn.execute(text(_DISCOVER_SQL))).mappings().all()]
    if full:
        return pick_full_shops(rows), "full"
    return pick_default_shops(rows), "default"


def row_limit(*, full: bool) -> int | None:
    return None if full else DEFAULT_ROW_LIMIT


def full_read_line() -> str:
    return "FULL READ: --full given, every sample and real shop and no per-query LIMIT"


def scope_line(shops: int, rows: int, mode: str) -> str:
    return f"ROWS_READ shops={shops} rows={rows} scope={mode}"


class RowCounter:
    """Rows the server returned to this tool: the sum of cursor rowcounts of every statement.
    Attach with `counter.attach(engine.sync_engine)`."""

    def __init__(self) -> None:
        self.rows = 0

    def on_execute(
        self, _conn: Any, cursor: Any, _statement: Any, _params: Any, _ctx: Any, _many: Any
    ) -> None:
        count = getattr(cursor, "rowcount", -1)
        if isinstance(count, int) and count > 0:
            self.rows += count

    def attach(self, sync_engine: Any) -> None:
        from sqlalchemy import event

        event.listen(sync_engine, "after_cursor_execute", self.on_execute)
