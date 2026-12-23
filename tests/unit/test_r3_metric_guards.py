"""R3 metric guards (R3-guards-meta): the Vietnamese copy, the entity table, one definition."""

from __future__ import annotations

from juli_backend.services.metrics.copy_vi import COPY_VI
from juli_backend.services.metrics.entities import ENTITIES, ID_FIELDS, entity
from juli_backend.services.metrics.registry import METRICS, Platform

# -- B1: Vietnamese copy (D580, D604) -----------------------------------------------------------


def test_every_metric_has_nonempty_vi_copy() -> None:
    empty = sorted(
        m.id
        for m in METRICS.values()
        if not (
            m.short_vi.strip()
            and m.formula_text.strip()
            and m.aliases_vi
            and all(a.strip() for a in m.aliases_vi)
        )
    )
    assert empty == []
    assert len(METRICS) == 120


def test_copy_ids_equal_metric_ids() -> None:
    assert set(COPY_VI) == set(METRICS)


# -- B2: the two Q233 labels --------------------------------------------------------------------


def test_q233_labels() -> None:
    assert METRICS["clicks"].label_vi == "Lượt nhấp"
    assert METRICS["flash_sale_product_units"].label_vi == "Số lượng bán sản phẩm Flash Sale"


# -- B3: the entity table -----------------------------------------------------------------------


def test_every_metric_level_has_an_entity_row() -> None:
    unresolved = sorted(
        (m.id, level.value, platform.value)
        for m in METRICS.values()
        for level in m.levels
        for platform in Platform
        if entity(platform, level) is None
    )
    assert unresolved == []
    assert all(m.levels for m in METRICS.values())


def test_every_metric_source_platform_has_an_entity_row() -> None:
    unresolved = sorted(
        (m.id, platform.value, level.value)
        for m in METRICS.values()
        for platform in m.sources
        for level in m.levels
        if entity(platform, level) is None
    )
    assert unresolved == []
    assert {row.id_field for row in ENTITIES} == set(ID_FIELDS.values())
