"""``returns.get_return_list`` -> the gateway's ``order_returns`` rows (spec v3 §6.5 row 5).

The gateway only moves the status of lines that exist, never down, never over a higher rank.
Shopee's return status as Juli's (our own map, spec §6.1 row 5), mapped only where the meaning
supports it, like the Connector's list (``return-map.ts``); everything else is ``unresolved``
(counted by combination, the line is not moved):

- ``CANCELLED`` (the buyer withdrew the request): ``keeps_own``;
- ``ACCEPTED`` with ``return_solution`` 0 (return and refund) and goods to send back
  (``needs_logistics``): ``refunded_accepted`` (refund granted, goods coming back);
- ``ACCEPTED`` refund only, ``REQUESTED``, ``PROCESSING``, ``JUDGING``, ``SELLER_DISPUTE``,
  ``CLOSED`` and any other: ``unresolved`` (the goods-back state needs the return's logistics
  status, which only a live return can show: SAPI-V1).

The combination is ``<return_solution>|api|<status>``. Field set from Shopee's API reference
(the sandbox had no return): live check in SAPI-V1.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from juli_backend.ingest.adapters.shopee_api.fields import amount, put, text

RETURN_AND_REFUND = 0
_RETURN_ID = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
_STATUS_KEY = re.compile(r"[^a-z0-9_]")


def return_status(status: str, solution: Any, needs_logistics: Any) -> str:
    if status == "CANCELLED":
        return "keeps_own"
    if status == "ACCEPTED" and solution == RETURN_AND_REFUND and needs_logistics is True:
        return "refunded_accepted"
    return "unresolved"


def combo_of(status: str, solution: Any) -> str:
    head = str(solution) if solution in (0, 1) else "x"
    return f"{head}|api|{_STATUS_KEY.sub('', status.lower())[:40]}"


def map_returns(
    returns: Iterable[Mapping[str, Any]], order_ref: Callable[[str], str]
) -> list[dict[str, Any]]:
    by_order: dict[str, dict[str, Any]] = {}
    for entry in returns:
        order_sn = text(entry.get("order_sn"), 64)
        status = text(entry.get("status"), 40)
        if order_sn is None or status is None:
            continue
        solution = entry.get("return_solution")
        row: dict[str, Any] = {
            "order_ref": order_ref(order_sn),
            "status": return_status(status, solution, entry.get("needs_logistics")),
            "combo": combo_of(status, solution),
        }
        put(row, "refund_amount", amount(entry.get("refund_amount")))
        return_sn = text(entry.get("return_sn"), 64)
        if return_sn is not None and _RETURN_ID.match(return_sn):
            row["return_id"] = return_sn
        # one row per order (the dataset's key): the newest return of the order wins
        previous = by_order.get(row["order_ref"])
        if previous is None or (entry.get("update_time") or 0) >= previous["_updated"]:
            by_order[row["order_ref"]] = {**row, "_updated": entry.get("update_time") or 0}
    return [{k: v for k, v in row.items() if k != "_updated"} for row in by_order.values()]
