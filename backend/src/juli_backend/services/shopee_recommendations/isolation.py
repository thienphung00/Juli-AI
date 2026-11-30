"""One item, one SAVEPOINT, for the daily learning job (r4, 30/11).

The learning job ran a whole shop in one transaction: any failure (one change set, one write,
a later step) rolled back every measured Thực tế with it. :func:`isolated` runs one step or one
item in its own SAVEPOINT: a failure is rolled back alone, counted per step and logged with the
exception's type, the step, the item id and the package frames (``describe_error``), never its
text (owner rule: no client values in logs); the shop's other work goes on and commits.

A rolled-back SAVEPOINT expires the ORM objects changed inside it. Touching an expired attribute
later in async code raises ``MissingGreenlet``, which is how one failure used to sink the steps
after it, so :func:`reload_expired` reloads them before the next item runs.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TypeVar

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.observability import describe_error as describe

logger = logging.getLogger(__name__)
T = TypeVar("T")
#: the message of every isolated failure line (one name to search the worker log for)
FAILED = "shopee_reco_learning_step_failed"


@dataclass
class Failures:
    """Failed steps / items of one shop's run, counted per step (counts only)."""

    by_step: dict[str, int] = field(default_factory=dict)
    by_type: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.by_step.values())

    def add(self, step: str, exc: BaseException) -> None:
        self.by_step[step] = self.by_step.get(step, 0) + 1
        name = type(exc).__name__
        self.by_type[name] = self.by_type.get(name, 0) + 1


def failure_line(exc: BaseException, step: str, item: object | None = None) -> str:
    """``type=X step=Y item=Z at file:line in fn <- ...``: never the exception's text."""
    head, _, where = describe(exc).partition(" at ")
    text = f"{head} step={step}" + (f" item={item}" if item is not None else "")
    return text + (f" at {where}" if where else "")


async def reload_expired(session: AsyncSession) -> None:
    """Reload every object a rolled-back SAVEPOINT expired (async code must not lazy-load)."""
    for obj in list(session.identity_map.values()):
        state = sa_inspect(obj, raiseerr=False)
        if state is None or not state.expired_attributes or state.was_deleted or state.detached:
            continue
        try:
            await session.refresh(obj)
        except Exception:  # gone (rolled-back insert): drop it rather than lazy-load it later
            session.expunge(obj)


async def isolated(
    session: AsyncSession,
    failures: Failures | None,
    step: str,
    run: Callable[[], Awaitable[T]],
    *,
    shop_id: uuid.UUID,
    item: object | None = None,
) -> tuple[bool, T | None]:
    """Run ``run()`` in its own SAVEPOINT. ``(True, value)`` on success; on failure the
    SAVEPOINT is rolled back, the failure counted and logged, and ``(False, None)`` returned."""
    try:
        async with session.begin_nested():
            return True, await run()
    except Exception as exc:
        if failures is not None:
            failures.add(step, exc)
        logger.warning(
            "%s %s",
            FAILED,
            failure_line(exc, step, item),
            extra={"shop_id": str(shop_id), "step": step, "error_type": type(exc).__name__},
        )
        await reload_expired(session)
        return False, None


__all__ = ["FAILED", "Failures", "failure_line", "isolated", "reload_expired"]
