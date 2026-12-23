"""R3 metric guards (R3-guards-meta): the Vietnamese copy, the entity table, one definition."""

from __future__ import annotations

from juli_backend.services.metrics.copy_vi import COPY_VI
from juli_backend.services.metrics.registry import METRICS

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
