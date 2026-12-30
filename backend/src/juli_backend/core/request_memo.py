"""A memo that lives for one read request: the same read is made once, not once per consumer.

Section timing on a real shop (T1, D787): one Tổng quan request rebuilt the same executed plan
about ten times (``month_plan.range_plans`` -> ``plans.get_plan`` per plan, for each consumer),
5-6 statements each at a pooler round trip. The memo lets the second consumer reuse the first's
result inside the same request.

Rules (S1 2026-12-29):

- **Request-scoped only.** The memo is a dict held in a context variable that
  :class:`ReadMemoMiddleware` opens per request and resets after it. Nothing is module-level, so
  two requests (two shops) never share an entry. Outside a request (workers, scripts, tests that
  do not open one) :func:`memoised` simply calls through.
- **Read requests only.** The middleware opens it for GET and HEAD; a write route has none.
- **A write clears it.** Any ORM flush in the request empties the memo (``after_flush``), so a
  read after a write is never served from before the write.
- Keys carry the shop id (and the caller's other inputs); a hit returns a deep copy, so a
  consumer that mutates its result cannot change what the next consumer reads.
"""

from __future__ import annotations

import copy
from collections.abc import Awaitable, Callable, Hashable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar

from sqlalchemy import event
from sqlalchemy.orm import Session

T = TypeVar("T")

_MEMO: ContextVar[dict[Hashable, Any] | None] = ContextVar("juli_request_memo", default=None)
_READ_METHODS = frozenset({"GET", "HEAD"})


@contextmanager
def request_memo() -> Iterator[dict[Hashable, Any]]:
    """Open a memo for the code inside (one read request); reset on exit."""
    memo: dict[Hashable, Any] = {}
    token = _MEMO.set(memo)
    try:
        yield memo
    finally:
        _MEMO.reset(token)


def clear() -> None:
    """Empty the open memo, if any (a write happened)."""
    memo = _MEMO.get()
    if memo is not None:
        memo.clear()


async def memoised(key: Hashable, load: Callable[[], Awaitable[T]]) -> T:
    """``load()``'s result, made once per open memo; a copy on every return."""
    memo = _MEMO.get()
    if memo is None:
        return await load()
    if key not in memo:
        memo[key] = await load()
    return copy.deepcopy(memo[key])


@event.listens_for(Session, "after_flush")
def _clear_on_flush(session: Session, flush_context: Any) -> None:
    clear()


class ReadMemoMiddleware:
    """Pure ASGI: opens :func:`request_memo` around a GET or HEAD request, nothing else."""

    def __init__(self, app: Callable[..., Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or scope.get("method") not in _READ_METHODS:
            await self.app(scope, receive, send)
            return
        with request_memo():
            await self.app(scope, receive, send)
