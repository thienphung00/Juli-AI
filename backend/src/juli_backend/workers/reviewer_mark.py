"""Celery signals of the partner reviewer mark (batch-1201, owner decision #174).

``before_task_publish`` stamps a message published under the mark; ``task_prerun`` /
``task_postrun`` set and clear the mark around a stamped task's run. What the mark means is
``services/reviewer/worker_mark``. The service is imported on call: ``celery_app`` imports this
module, and must stay importable before the service layer is.
"""

from __future__ import annotations

from typing import Any

from celery.signals import before_task_publish, task_postrun, task_prerun


def _stamp(headers: dict[str, Any] | None = None, **_: Any) -> None:
    from juli_backend.services.reviewer import stamp_task_headers

    if headers is not None:
        stamp_task_headers(headers)


def _enter(task_id: str, task: Any, **_: Any) -> None:
    from juli_backend.services.reviewer import enter_task_scope

    enter_task_scope(task_id, task.request)


def _leave(task_id: str, **_: Any) -> None:
    from juli_backend.services.reviewer import leave_task_scope

    leave_task_scope(task_id)


def connect_reviewer_mark() -> None:
    """Connect the three signals (idempotent: Celery keeps one receiver per function)."""
    before_task_publish.connect(_stamp, weak=False)
    task_prerun.connect(_enter, weak=False)
    task_postrun.connect(_leave, weak=False)
