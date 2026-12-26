"""ETL-G4 (G4-A8): the agent-table read rows and ``orders_at_or_above`` live in the registry.

Each row names a column the table really has; the basis is written once (the product basis,
D693 Q3); both platforms; nothing is added to ``METRICS`` or the generated contract (no reader
yet, as ``MARKET_GOLD_SOURCES``).
"""

from __future__ import annotations

from decimal import Decimal

from juli_backend.models.agent_tables import AGENT_TABLE_MODELS
from juli_backend.services.metrics import registry
from juli_backend.services.metrics.registry import Platform


def test_every_source_row_names_a_real_column_of_an_agent_table() -> None:
    tables = {m.__tablename__: {c.name for c in m.__table__.columns} for m in AGENT_TABLE_MODELS}
    rows = registry.AGENT_TABLE_SOURCES
    assert len(rows) >= len(tables)
    for metric_id, spec in rows.items():
        assert spec.dataset in tables, metric_id
        assert spec.field in tables[spec.dataset], metric_id
        assert spec.available_on == frozenset(Platform), metric_id
        assert spec.order_basis is registry.OrderBasis.confirmed, metric_id
    assert {s.dataset for s in rows.values()} == set(tables)


def test_the_basis_is_written_once() -> None:
    note = registry.AGENT_TABLE_BASIS_NOTE
    assert "counts_in_product_sales" in note
    assert all(s.note.startswith(note) for s in registry.AGENT_TABLE_SOURCES.values())


def test_nothing_enters_metrics_or_the_contract() -> None:
    assert not set(registry.AGENT_TABLE_SOURCES) & set(registry.METRICS)
    assert "orders_at_or_above" not in registry.METRICS


def test_orders_at_or_above_is_a_registry_helper() -> None:
    spec = registry.AGENT_TABLE_METRICS["orders_at_or_above"]
    assert spec.formula == ("helper", "orders_at_or_above")
    assert spec.summable is False


def test_orders_at_or_above_reads_band_floors() -> None:
    bands = {
        0: 4,
        registry.AGENT_BAND_STEP_VND: 3,
        2 * registry.AGENT_BAND_STEP_VND: 2,
        5 * registry.AGENT_BAND_STEP_VND: 1,
    }
    # a threshold on a band floor is exact
    assert registry.orders_at_or_above(bands, Decimal(100_000)) == (3, 100_000)
    # inside a band: the next floor up (orders certainly at or above it), floor stated
    assert registry.orders_at_or_above(bands, Decimal(60_000)) == (3, 100_000)
    assert registry.orders_at_or_above(bands, Decimal(0)) == (10, 0)
    assert registry.orders_at_or_above(bands, Decimal(400_000)) == (0, 400_000)
    # no band row at all: unknown, never 0
    assert registry.orders_at_or_above({}, Decimal(100_000)) is None
