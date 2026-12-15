"""Stock alert: the only module other modules may import (``[forbidden.stock_alert]``).

What outside code uses today: the history write on ``item_snapshot`` ingest; the restock plan,
forecast, stock basis and data readers (exports, Kế hoạch sheet, analytics agent, funnel); the
untracked-variation card effect (recommendations, builder outcome); the sample-shop check. The
consumers still import the old paths (shims) until Phase 5, then move here.
"""

from __future__ import annotations

from juli_backend.domains.stock_alert.models.stock_alert import ShopeeStockHistory
from juli_backend.domains.stock_alert.services import (
    cards,
    data,
    forecast,
    history,
    restock,
    stock_basis,
)
from juli_backend.domains.stock_alert.services.cards import stock_warnings
from juli_backend.domains.stock_alert.services.restock import COVER_DAYS, LEAD_DAYS
from juli_backend.domains.stock_alert.services.settings import is_sample_shop

__all__ = [
    "COVER_DAYS",
    "LEAD_DAYS",
    "ShopeeStockHistory",
    "cards",
    "data",
    "forecast",
    "history",
    "is_sample_shop",
    "restock",
    "stock_basis",
    "stock_warnings",
]
