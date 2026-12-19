"""Stock alert: the only module other modules may import (``[forbidden.stock_alert]``).

What outside code uses today: the history write on ``item_snapshot`` ingest; the restock plan,
forecast, stock basis and data readers (exports, Kế hoạch sheet, analytics agent, funnel); the
untracked-variation card effect (recommendations, builder outcome); the sample-shop check. The
consumers still import the old paths (shims) until Phase 5, then move here.

The e-mail (``email/``, ETL-M8) is a surface over the domain and reads it through this facade
only (``[forbidden.stock_alert_email]``): the day's computation (``day``), the settings and the
eligibility rules, the send/unsubscribe tables and the stock basis. The per-shop chain's
``alerts`` step calls ``day`` here as well.
"""

from __future__ import annotations

from juli_backend.domains.stock_alert.models.stock_alert import (
    KIND_ALERT,
    KIND_EMPTY,
    KIND_NO_READ,
    ShopeeStockAlertSend,
    ShopeeStockAlertUnsubscribe,
    ShopeeStockHistory,
)
from juli_backend.domains.stock_alert.services import (
    cards,
    data,
    day,
    eligibility,
    forecast,
    history,
    restock,
    settings,
    stock_basis,
)
from juli_backend.domains.stock_alert.services.cards import stock_warnings
from juli_backend.domains.stock_alert.services.restock import COVER_DAYS, LEAD_DAYS
from juli_backend.domains.stock_alert.services.settings import is_sample_shop

__all__ = [
    "COVER_DAYS",
    "KIND_ALERT",
    "KIND_EMPTY",
    "KIND_NO_READ",
    "LEAD_DAYS",
    "ShopeeStockAlertSend",
    "ShopeeStockAlertUnsubscribe",
    "ShopeeStockHistory",
    "cards",
    "data",
    "day",
    "eligibility",
    "forecast",
    "history",
    "is_sample_shop",
    "restock",
    "settings",
    "stock_basis",
    "stock_warnings",
]
