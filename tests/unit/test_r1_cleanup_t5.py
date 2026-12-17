"""R1 follow-ups (batch-1217 t5): cancelled strings read facts.order_status, no number changes."""

from __future__ import annotations

import ast
import inspect

import pandas as pd

from juli_backend.ai.features import anomaly
from juli_backend.domains.stock_alert.services import data as stock_data
from juli_backend.facts.order_status import OrderStatus


def _string_constants(module: object) -> set[str]:
    tree = ast.parse(inspect.getsource(module))  # type: ignore[arg-type]
    return {
        n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }


def test_stock_alert_cancelled_is_the_fact_status() -> None:
    assert stock_data.CANCELLED is OrderStatus.CANCELLED


def test_anomaly_has_no_private_cancelled_literal() -> None:
    assert "cancelled" not in _string_constants(anomaly)


def test_anomaly_seller_fault_cancel_rate_numbers_pinned() -> None:
    ref = pd.Timestamp("2026-01-31", tz="UTC")
    orders = pd.DataFrame(
        {
            "shop_id": ["a", "a", "a", "a", "b"],
            "created_at": pd.to_datetime(["2026-01-30"] * 5, utc=True),
            "status": ["cancelled", "cancelled", "delivered", "delivered", "cancelled"],
            "is_seller_fault": [True, False, False, False, None],
        }
    )
    got = anomaly._compute_seller_fault_cancel_rate_30d(orders, ref)
    rates = dict(zip(got["shop_id"], got["seller_fault_cancel_rate_30d"], strict=True))
    assert rates["a"] == 0.25
    assert pd.isna(rates["b"])
