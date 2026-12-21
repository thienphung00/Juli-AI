"""The action-card refresh dispatcher port (bound to Celery in `workers/dispatch_binding.py`)."""

from __future__ import annotations

from typing import Protocol


class RefreshDispatcher(Protocol):
    def enqueue(self, shop_id: str) -> str: ...


_refresh_dispatcher: RefreshDispatcher | None = None


def get_refresh_dispatcher() -> RefreshDispatcher:
    if _refresh_dispatcher is None:
        raise RuntimeError(
            "Action card refresh dispatcher is not bound; call bind_celery_dispatchers() at startup"
        )
    return _refresh_dispatcher


def set_refresh_dispatcher(dispatcher: RefreshDispatcher | None) -> None:
    global _refresh_dispatcher
    _refresh_dispatcher = dispatcher
