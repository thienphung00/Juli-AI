"""``shop.ingested``: the one event ingest emits when it has stored a shop's data (ETL-R2).

Ingest (L0) never calls the levels above it. A write that stored a shop's data emits one
:class:`ShopIngested` per post. The event is held on the session and handed to the dispatcher
only after the session's OUTERMOST transaction has committed (the same rule as
``kpi_cache.data_version.bump_after_commit``): a rolled-back write emits nothing, and a reader
started by the event always sees the committed rows.

The dispatcher is registered from above (``workers/tasks/shop_chain.py`` calls
:func:`set_dispatcher` on import): it starts the shop's job chain (facts → gold rebuild →
windows and baselines → data check → signals → card sync → measurement). With no dispatcher (a
process that never imported the chain), the events are logged and dropped; the nightly catch-up
rebuilds every shop with no chain run that day.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

SHOP_INGESTED = "shop.ingested"
_PENDING = "juli_shop_ingested_pending"

Dispatcher = Callable[[list["ShopIngested"]], None]
_dispatcher: Dispatcher | None = None


@dataclass(frozen=True)
class ShopIngested:
    """One stored post of one shop. ``changed``: a stored value may have changed (D416); a post
    that changed nothing still emits (its read unblocks the Connector's waiting readers) but
    rebuilds nothing. JSON-safe through :meth:`to_json` / :meth:`from_json` (Celery's json)."""

    shop_id: uuid.UUID
    platform: str
    dataset: str
    start: date
    end: date
    changed: bool = True
    order_refs: tuple[str, ...] = ()
    raw_payload_id: uuid.UUID | None = None
    captured_at: datetime | None = None
    #: the read came from the Connector on a platform whose reads go through it
    connector_read: bool = False
    #: ids just read back, for the execution verification (Contract C)
    item_ids: tuple[str, ...] = ()
    voucher_ids: tuple[str, ...] = ()
    #: the post carries stock snapshots (``stock_history`` is written from its raw rows)
    stock_snapshot: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        out = asdict(self)
        out["shop_id"] = str(self.shop_id)
        out["start"] = self.start.isoformat()
        out["end"] = self.end.isoformat()
        out["order_refs"] = list(self.order_refs)
        out["item_ids"] = list(self.item_ids)
        out["voucher_ids"] = list(self.voucher_ids)
        out["raw_payload_id"] = str(self.raw_payload_id) if self.raw_payload_id else None
        out["captured_at"] = self.captured_at.isoformat() if self.captured_at else None
        return out

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ShopIngested:
        return cls(
            shop_id=uuid.UUID(str(data["shop_id"])),
            platform=str(data["platform"]),
            dataset=str(data["dataset"]),
            start=date.fromisoformat(data["start"]),
            end=date.fromisoformat(data["end"]),
            changed=bool(data.get("changed", True)),
            order_refs=tuple(data.get("order_refs") or ()),
            raw_payload_id=uuid.UUID(data["raw_payload_id"])
            if data.get("raw_payload_id")
            else None,
            captured_at=(
                datetime.fromisoformat(data["captured_at"]) if data.get("captured_at") else None
            ),
            connector_read=bool(data.get("connector_read", False)),
            item_ids=tuple(data.get("item_ids") or ()),
            voucher_ids=tuple(data.get("voucher_ids") or ()),
            stock_snapshot=bool(data.get("stock_snapshot", False)),
            extra=dict(data.get("extra") or {}),
        )


#: an input the seller (or Ops) changed: costs, rules, settings (``shop_inputs``). No gold day
#: to rebuild; the chain re-runs the shop's signals and cards on it.
SHOP_INPUTS = "shop_inputs"


def input_changed(
    shop_id: uuid.UUID, changed_at: datetime | None = None, *, platform: str = "shopee"
) -> ShopIngested:
    moment = changed_at or datetime.now(UTC)
    day = (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(UTC).date()
    return ShopIngested(
        shop_id=shop_id, platform=platform, dataset=SHOP_INPUTS, start=day, end=day, changed=True
    )


def set_dispatcher(dispatcher: Dispatcher | None) -> Dispatcher | None:
    """Register the function that receives the committed events; returns the previous one."""
    global _dispatcher
    previous, _dispatcher = _dispatcher, dispatcher
    return previous


def emit(session: Any, ingested: ShopIngested) -> None:
    """Hold ``ingested`` until ``session``'s outermost transaction commits."""
    _install()
    sync_session: Session = getattr(session, "sync_session", session)
    sync_session.info.setdefault(_PENDING, []).append(ingested)


def pending(session: Any) -> list[ShopIngested]:
    """The events this session holds (not committed yet); for an in-session caller."""
    sync_session: Session = getattr(session, "sync_session", session)
    return list(sync_session.info.get(_PENDING, ()))


def take_pending(session: Any) -> list[ShopIngested]:
    """Remove and return the held events (a caller that handles them itself, e.g. a loader that
    rebuilds every day once at the end)."""
    sync_session: Session = getattr(session, "sync_session", session)
    return list(sync_session.info.pop(_PENDING, ()))


def dispatch(events: Iterable[ShopIngested]) -> None:
    batch = list(events)
    if not batch:
        return
    if _dispatcher is None:
        logger.warning("shop_ingested_no_dispatcher", extra={"events": len(batch)})
        return
    try:
        _dispatcher(batch)
    except Exception as exc:  # a lost event is repaired by the nightly catch-up; never raise
        logger.error(
            "shop_ingested_dispatch_failed",
            extra={"events": len(batch), "error_type": type(exc).__name__},
        )


def _outermost(session: Session) -> bool:
    return not session.in_nested_transaction()


def _on_commit(session: Session) -> None:
    if not _outermost(session):
        return
    dispatch(session.info.pop(_PENDING, ()))


def _on_rollback(session: Session) -> None:
    if _outermost(session):
        session.info.pop(_PENDING, None)


def _on_soft_rollback(session: Session, previous: Any) -> None:
    if getattr(previous, "parent", None) is None:
        session.info.pop(_PENDING, None)


def _on_transaction_end(session: Session, transaction: Any) -> None:
    """The root transaction is over (closed without a commit): nothing held survives it."""
    if getattr(transaction, "parent", None) is None:
        session.info.pop(_PENDING, None)


_installed = False


def _install() -> None:
    global _installed
    if not _installed:
        event.listen(Session, "after_commit", _on_commit)
        event.listen(Session, "after_rollback", _on_rollback)
        event.listen(Session, "after_soft_rollback", _on_soft_rollback)
        event.listen(Session, "after_transaction_end", _on_transaction_end)
        _installed = True


__all__ = [
    "SHOP_INGESTED",
    "SHOP_INPUTS",
    "Dispatcher",
    "ShopIngested",
    "dispatch",
    "emit",
    "input_changed",
    "pending",
    "set_dispatcher",
    "take_pending",
]
