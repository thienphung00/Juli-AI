"""The reviewer mark on queued work (batch-1201, owner decisions #174 / #177).

The API marks a reviewer's request (``integrations.tiktok.mark_reviewer_session``). A task that
request publishes must carry the mark to the worker, or the worker would treat it as a seller's:

- :func:`stamp_task_headers` (publish side) adds the :data:`TASK_HEADER` message header while
  the mark is set -- also for a task a marked task publishes itself;
- :func:`enter_task_scope` / :func:`leave_task_scope` (worker side) set the mark for the run of a
  task that carries the header, and take it off again;
- :func:`reviewer_work_allowed` is the question the worker's write paths ask: a reviewer's work
  reaches a platform only for Juli's own writable TikTok sandbox shop. Never the sample shop
  (no fallback to the sandbox merchant), never a seller's.

``workers/reviewer_mark.py`` connects the first two to Celery's signals.
"""

from __future__ import annotations

import uuid
from contextlib import AbstractContextManager
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.integrations.tiktok import reviewer_session, reviewer_session_active
from juli_backend.services.reviewer import sandbox

#: The Celery message header of a task a partner reviewer's request caused.
TASK_HEADER = "juli_reviewer_session"

#: The open mark of each marked task this process is running, by task id.
_open: dict[str, AbstractContextManager[None]] = {}


def stamp_task_headers(headers: dict[str, Any]) -> None:
    """Add :data:`TASK_HEADER` to a message being published under the reviewer mark."""
    if reviewer_session_active():
        headers[TASK_HEADER] = True


def _marked(request: Any) -> bool:
    """Whether a task request carries the header. A worker's request holds the message headers
    as its own fields; an eager ``apply`` keeps them under ``headers``."""
    if request is None:
        return False
    nested = request.get("headers") or {}
    return bool(request.get(TASK_HEADER) or nested.get(TASK_HEADER))


def enter_task_scope(task_id: str, request: Any) -> None:
    """Set the mark for this run of a marked task (a task without the header: nothing)."""
    if not _marked(request):
        return
    scope = reviewer_session()
    scope.__enter__()
    _open[task_id] = scope


def leave_task_scope(task_id: str) -> None:
    """Take off the mark :func:`enter_task_scope` set for this task, if it set one."""
    scope = _open.pop(task_id, None)
    if scope is not None:
        scope.__exit__(None, None, None)


async def reviewer_work_allowed(session: AsyncSession, shop_id: uuid.UUID) -> bool:
    """True outside a reviewer's work. Inside it, only for Juli's writable sandbox shop."""
    if not reviewer_session_active():
        return True
    # The pin facts are tenant rows: read under the shop's own scope (a worker may hold none).
    async with with_shop_scope(session, shop_id):
        pin = await sandbox.classify_pin(session, shop_id)
    return pin.sandbox and pin.writes_enabled


__all__ = [
    "TASK_HEADER",
    "enter_task_scope",
    "leave_task_scope",
    "reviewer_work_allowed",
    "stamp_task_headers",
]
