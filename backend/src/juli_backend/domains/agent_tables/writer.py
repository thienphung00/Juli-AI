"""ETL-G4: write the agent-table rows of some shop-days (no commit; one writer per table).

Called by the per-shop chain's ``windows`` step after the metric windows (the days gold
rebuilt) and by ``scripts/rebuild_agent_tables.py`` (every day the shop has). The caller hands
in the days and their order lines as :class:`~.compute.AgentLine` values: the lines are read at
level L6 through the profit engine's own reading (``jobs/shop_chain.load_agent_lines``), so this
L3 module imports nothing above it (the R3 layers ratchet).

A day whose fresh rows equal its stored rows (figures, business, platform and version) is not
written (D602 pattern: a rerun with no changed day writes nothing); a changed day is replaced
whole, in each table where it changed; a day that lost all its lines loses its rows.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.agent_tables.compute import (
    AGENT_TABLES_VERSION,
    TABLES,
    AgentLine,
    day_rows,
)
from juli_backend.domains.agent_tables.repository import AgentTablesRepo


@dataclass
class AgentTablesReport:
    """What one write did (counts only: no figure, no item id)."""

    days: int = 0
    #: table -> days rewritten
    days_written: dict[str, int] = field(default_factory=dict)
    #: table -> rows written
    rows: dict[str, int] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {"days": self.days, "days_written": self.days_written, "rows": self.rows}

    def add(self, other: AgentTablesReport) -> None:
        self.days += other.days
        for table in TABLES:
            self.days_written[table] = self.days_written.get(table, 0) + other.days_written.get(
                table, 0
            )
            self.rows[table] = self.rows.get(table, 0) + other.rows.get(table, 0)


def _canon(value: Any) -> Any:
    return str(value.normalize()) if isinstance(value, Decimal) else value


def _bag(rows: Iterable[Mapping[str, Any]]) -> Counter[tuple[tuple[str, Any], ...]]:
    return Counter(tuple(sorted((k, _canon(v)) for k, v in r.items())) for r in rows)


def fresh_rows(
    platform: str,
    business_id: uuid.UUID | None,
    days: Iterable[date],
    lines: Iterable[AgentLine],
) -> dict[str, dict[date, list[dict[str, Any]]]]:
    """table -> day -> the rows the day's lines give (a day without basis lines: none)."""
    by_day: dict[date, list[AgentLine]] = defaultdict(list)
    for ln in lines:
        by_day[ln.day].append(ln)
    out: dict[str, dict[date, list[dict[str, Any]]]] = {t: {} for t in TABLES}
    for day in sorted(set(days)):
        stamp = {
            "day": day,
            "platform": platform,
            "business_id": business_id,
            "derivation_version": AGENT_TABLES_VERSION,
        }
        for table, rows in day_rows(platform, by_day.get(day, ())).items():
            out[table][day] = [{**r, **stamp} for r in rows]
    return out


async def write_days(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    days: Iterable[date],
    lines: Iterable[AgentLine],
    *,
    write: bool = True,
) -> AgentTablesReport:
    """Rewrite the days in ``days`` whose rows changed, from ``lines`` (lines of other days are
    ignored). ``write=False``: count what would be written, write nothing (dry run)."""
    wanted = sorted(set(days))
    report = AgentTablesReport(days=len(wanted))
    if not wanted:
        return report
    repo = AgentTablesRepo(session)
    business_id = await repo.business_of(shop_id)
    fresh = fresh_rows(platform, business_id, wanted, lines)
    for table in TABLES:
        stored = await repo.stored(table, shop_id, wanted) if write else {}
        changed: list[date] = [
            d
            for d in wanted
            if not write or _bag(fresh[table].get(d, ())) != _bag(stored.get(d, ()))
        ]
        rows: Sequence[dict[str, Any]] = [r for d in changed for r in fresh[table].get(d, ())]
        if write and changed:
            await repo.replace_days(shop_id, table, changed, rows)
        report.days_written[table] = len(changed)
        report.rows[table] = len(rows)
    return report


async def clear_shop(session: AsyncSession, shop_id: uuid.UUID) -> None:
    """Every agent-table row of the shop (a full rebuild starts here)."""
    await AgentTablesRepo(session).clear_shop(shop_id)


__all__ = ["AgentTablesReport", "clear_shop", "fresh_rows", "write_days"]
