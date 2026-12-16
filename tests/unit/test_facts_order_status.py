"""Facts library, order-status rule (R1.F1-F4): values pinned on the unchanged code first.

The pin tables ran green against ``shopee_profit.order_profit`` and the scattered private sets
before anything moved; the same tables must stay green after every site reads
``juli_backend.facts.order_status`` (D453 behaviour freeze, D484 Q1 shims).
"""

from __future__ import annotations

import ast
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from juli_backend.facts import order_status as facts
from juli_backend.models.models import Order
from juli_backend.models.order_status import CANCELLED_SPELLINGS
from juli_backend.models.shopee_profit import ORDER_LINE_STATUSES
from juli_backend.services.shop_diagnosis_daily import orders_source, refresh
from juli_backend.services.shopee_profit import order_profit
from juli_backend.services.shopee_profit.order_profit import (
    REFUND_STATUSES,
    OrderStatus,
    counts_in_product_sales,
    counts_in_sales,
    status_from_stored,
)

# --- pins that run on the unchanged code and after the move ----------------------------------

#: stored value -> OrderStatus (``status_from_stored``); None and values outside the stored
#: vocabulary are UNKNOWN, a stored value with no member is in transit.
STORED_TABLE: list[tuple[str | None, OrderStatus]] = [
    ("delivered", OrderStatus.DELIVERED),
    ("cancelled", OrderStatus.CANCELLED),
    ("returned", OrderStatus.RETURNED),
    ("refunded_accepted", OrderStatus.REFUNDED_ACCEPTED),
    ("refunded_not_received", OrderStatus.REFUNDED_NOT_RECEIVED),
    ("in_transit", OrderStatus.IN_TRANSIT),
    ("pending", OrderStatus.IN_TRANSIT),
    ("on_hold", OrderStatus.IN_TRANSIT),
    ("confirmed", OrderStatus.IN_TRANSIT),
    ("awaiting_magic", OrderStatus.UNKNOWN),
    (None, OrderStatus.UNKNOWN),
]


@pytest.mark.parametrize(("stored", "expected"), STORED_TABLE)
def test_status_from_stored_table_unchanged(stored: str | None, expected: OrderStatus) -> None:
    assert status_from_stored(stored) is expected


def test_refund_statuses_are_the_three_return_statuses() -> None:
    assert REFUND_STATUSES == {
        OrderStatus.REFUNDED_ACCEPTED,
        OrderStatus.REFUNDED_NOT_RECEIVED,
        OrderStatus.RETURNED,
    }


@pytest.mark.parametrize(
    ("status", "sale", "product_sale"),
    [
        (OrderStatus.DELIVERED, True, True),
        (OrderStatus.IN_TRANSIT, True, True),
        (OrderStatus.UNKNOWN, True, True),
        (OrderStatus.CANCELLED, True, False),
        (OrderStatus.RETURNED, False, False),
        (OrderStatus.REFUNDED_ACCEPTED, False, False),
        (OrderStatus.REFUNDED_NOT_RECEIVED, False, False),
        (None, True, True),
    ],
)
def test_counts_in_sales_table_unchanged(
    status: OrderStatus | None, sale: bool, product_sale: bool
) -> None:
    line: Any = SimpleNamespace() if status is None else SimpleNamespace(status=status)
    assert counts_in_sales(line) is sale
    assert counts_in_product_sales(line) is product_sale


def test_stored_statuses_are_in_the_writer_vocabulary() -> None:
    members = {s.value for s in OrderStatus if s is not OrderStatus.UNKNOWN}
    assert members <= set(ORDER_LINE_STATUSES)


# --- the scattered sites keep their answers (F2, F4) -----------------------------------------


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("cancelled", True),
        ("CANCELED", True),
        ("CANCEL", True),
        ("cancel", True),
        ("returned", True),
        ("refunded", True),
        ("completed", True),
        ("delivered", True),
        ("on_hold", True),
        ("unpaid", False),
        ("shipped_in_error", False),
        ("", False),
        (None, False),
    ],
)
def test_diagnosis_refresh_qualifies_table_unchanged(status: str | None, expected: bool) -> None:
    assert refresh._qualifies(status) is expected


@pytest.mark.parametrize(
    ("status", "expected"),
    [("CANCELLED", True), ("canceled", True), ("CANCEL", True), ("COMPLETED", False)],
)
def test_seller_fault_cancel_table(status: str, expected: bool) -> None:
    # R1.F4: the site missed ``CANCEL`` (False before the move); it now reads the one rule. The
    # read-only probe of silver ``orders`` found 0 rows with that status, so no number moves.
    from juli_backend.services.aggregates import computed_kpis

    order: Any = SimpleNamespace(is_seller_fault=True, status=status)
    assert computed_kpis._is_seller_fault_cancel(order) is expected
    fault_free: Any = SimpleNamespace(is_seller_fault=False, status=status)
    assert computed_kpis._is_seller_fault_cancel(fault_free) is False


def test_paid_order_statuses_pinned() -> None:
    assert orders_source.PAID_ORDER_STATUSES == {
        "confirmed",
        "shipped",
        "delivered",
        "on_hold",
        "awaiting_shipment",
        "partially_shipping",
        "awaiting_collection",
        "in_transit",
        "completed",
    }


def test_profit_bridge_status_sets_pinned() -> None:
    from juli_backend.services.exports import profit_bridge

    assert profit_bridge.LOST_STATUSES == {OrderStatus.CANCELLED}
    assert profit_bridge.PENDING_STATUSES == {OrderStatus.IN_TRANSIT}
    assert profit_bridge.REFUND_BRIDGE_STATUSES == REFUND_STATUSES


def test_not_finished_statuses_pinned() -> None:
    from juli_backend.services.shopee_profit import shop_profit

    found = getattr(shop_profit, "NOT_FINISHED_STATUSES", None) or shop_profit._NOT_FINISHED
    assert found == {OrderStatus.IN_TRANSIT, OrderStatus.UNKNOWN}


def test_order_profit_module_still_exports_the_status_names() -> None:
    for name in (
        "OrderStatus",
        "REFUND_STATUSES",
        "status_from_stored",
        "counts_in_sales",
        "counts_in_product_sales",
    ):
        assert hasattr(order_profit, name)


def test_cancel_spelling_set_values() -> None:
    assert CANCELLED_SPELLINGS == {"CANCELLED", "CANCELED", "CANCEL"}


# --- new rows: one module, same objects, one spelling set -----------------------------------

REPO = Path(__file__).resolve().parents[2]
FACTS = REPO / "backend/src/juli_backend/facts"


def test_facts_order_status_same_as_order_profit() -> None:
    for name in (
        "OrderStatus",
        "REFUND_STATUSES",
        "status_from_stored",
        "counts_in_sales",
        "counts_in_product_sales",
    ):
        assert getattr(order_profit, name) is getattr(facts, name), name


def test_facts_import_paths_same_object() -> None:
    from juli_backend.services.exports import profit_bridge
    from juli_backend.services.ingest import canonical
    from juli_backend.services.shopee_profit import shop_profit

    assert profit_bridge.LOST_STATUSES is facts.LOST_STATUSES
    assert profit_bridge.PENDING_STATUSES is facts.PENDING_STATUSES
    assert profit_bridge.REFUND_BRIDGE_STATUSES is facts.REFUND_STATUSES
    assert shop_profit.NOT_FINISHED_STATUSES is facts.NOT_FINISHED_STATUSES
    assert refresh.REVERSED_STATUSES is facts.REVERSED_STORED_STATUSES
    assert orders_source.PAID_ORDER_STATUSES is facts.PAID_STORED_STATUSES
    assert not hasattr(canonical, "compute_status")  # callers read ``status_from_stored``


def test_one_cancel_spelling_set() -> None:
    from juli_backend.models import order_status as writer
    from juli_backend.services import gold_kpi_envelope_serving as gold
    from juli_backend.services.order_costs import store

    assert facts.CANCELLED_SPELLINGS is writer.CANCELLED_SPELLINGS
    assert set(facts.CANCELLED_PLATFORM_STATUSES) == set(writer.CANCELLED_SPELLINGS)
    assert gold.CANCELLED_ORDER_STATUSES is facts.CANCELLED_PLATFORM_STATUSES
    assert set(store._PRICE_SKIP_STATUSES) == {"PENDING", "UNPAID", *writer.CANCELLED_SPELLINGS}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("CANCELLED", True),
        ("CANCELED", True),
        ("CANCEL", True),
        ("cancelled", True),
        ("canceled", True),
        ("Cancel", True),
        (" cancel ", True),
        ("returned", False),
        ("completed", False),
        ("", False),
        (None, False),
    ],
)
def test_is_cancelled_accepts_every_spelling_any_case(value: str | None, expected: bool) -> None:
    assert facts.is_cancelled(value) is expected


def test_every_stored_status_set_is_inside_the_writer_vocabulary() -> None:
    sets = (
        facts.REFUND_STATUSES,
        facts.NOT_FINISHED_STATUSES - {OrderStatus.UNKNOWN},
        facts.LOST_STATUSES,
        facts.PENDING_STATUSES,
    )
    for group in sets:
        assert {s.value for s in group} <= set(ORDER_LINE_STATUSES)


def test_no_private_cancelled_set_remains() -> None:
    """R1.F2: outside ``models/order_status.py`` and ``facts/`` no source file spells out the
    cancelled set (``"CANCELED"`` together with ``"CANCELLED"``)."""
    src = REPO / "backend/src/juli_backend"
    allowed = {src / "models/order_status.py"}
    found = []
    for file in src.rglob("*.py"):
        if file in allowed or FACTS in file.parents:
            continue
        text = file.read_text(encoding="utf-8")
        if '"CANCELED"' in text and '"CANCELLED"' in text:
            found.append(file.relative_to(REPO).as_posix())
    # ``action_cards/group_net.py`` is K1's file (money lines only): its set is a reported gap
    assert found == ["backend/src/juli_backend/services/action_cards/group_net.py"]


def test_facts_imports_no_upper_layer() -> None:
    """R1.F8: ``facts`` reads only ``core``, ``models``, ``repositories``, ``database``."""
    upper = tuple(
        f"juli_backend.{pkg}" for pkg in ("services", "api", "workers", "ai", "integrations")
    ) + ("juli_backend.domains",)
    found = []
    for file in sorted(FACTS.glob("*.py")):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            modules = (
                [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else []
            )
            found += [f"{file.name}: {m}" for m in modules if m.startswith(upper)]
    assert found == []


#: Imported names of the moved objects at the old path when the shim landed (R1; 42 src + 48
#: tests files import from ``order_profit``, 82 of the names are moved ones). A ceiling: lower
#: it when a caller moves to ``juli_backend.facts``; never raise it.
MOVED = {
    "OrderStatus",
    "REFUND_STATUSES",
    "status_from_stored",
    "counts_in_sales",
    "counts_in_product_sales",
}
SHIM_IMPORTER_CEILING = 82


def test_order_profit_shim_importers_do_not_grow() -> None:
    count = 0
    for base in ("backend/src", "tests"):
        for file in (REPO / base).rglob("*.py"):
            if file.name == "order_profit.py" or FACTS in file.parents:
                continue
            text = file.read_text(encoding="utf-8")
            if "shopee_profit.order_profit" not in text and "shopee_profit import" not in text:
                continue
            for node in ast.walk(ast.parse(text)):
                if (
                    isinstance(node, ast.ImportFrom)
                    and node.module == "juli_backend.services.shopee_profit.order_profit"
                ):
                    count += sum(1 for a in node.names if a.name in MOVED)
    assert count <= SHIM_IMPORTER_CEILING, count


async def test_gold_envelope_counts_a_cancel_row_as_cancelled(session: Any, shop: Any) -> None:
    """R1.F4: a ``CANCEL`` (the webhook's spelling) row is a cancelled order in the five Demo
    Main KPIs: not in GMV, in the cancelled count (the probe found no such row in production)."""
    from juli_backend.services.gold_kpi_envelope_serving import _order_day_aggregates

    moment = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
    for status, amount in (("COMPLETED", "100"), ("CANCEL", "40"), ("CANCELED", "25")):
        session.add(
            Order(
                shop_id=shop.id,
                tiktok_order_id=f"o-{status}-{uuid.uuid4().hex[:6]}",
                status=status,
                total_amount=Decimal(amount),
                currency="VND",
                update_time=moment,
                tiktok_created_at=moment,
            )
        )
    await session.flush()
    total, cancelled, _, gmv, _ = await _order_day_aggregates(session, shop.id)
    assert (total, cancelled, gmv) == (3, 2, Decimal("100"))


def test_tiktok_mapping_reads_the_one_spelling_set_and_imports_cold() -> None:
    """R1.F3: the mapping's seller-fault rule uses ``models.order_status`` (no private set), and
    importing the integration package first still works (no import cycle through ``models``)."""
    import subprocess
    import sys

    src = Path(__file__).resolve().parents[2] / "backend/src"
    done = subprocess.run(
        [sys.executable, "-c", "import juli_backend.integrations.tiktok.mapping"],
        env={"PYTHONPATH": str(src), "PATH": ""},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-400:]
    from juli_backend.integrations.tiktok.mapping import normalize_order

    for status in ("CANCELLED", "CANCELED", "CANCEL", "cancel"):
        order = normalize_order(
            {"order_id": "1", "status": status, "cancellation_initiator": "SELLER"}
        )
        assert order["is_seller_fault"] is True, status
    assert "is_seller_fault" not in normalize_order(
        {"order_id": "1", "status": "COMPLETED", "cancellation_initiator": "SELLER"}
    )
