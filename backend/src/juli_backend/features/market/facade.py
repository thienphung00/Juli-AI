"""The door of module 12 (Market and forecast). Outside code imports from here, not the internals.

Until Phase 5 the existing consumers keep their old shim imports (``services.forecast.*``,
``services.market_stats``, ``models.market``); new code uses this facade.
"""

from __future__ import annotations

from juli_backend.domains.market_forecast.services.forecast import triggers as trg
from juli_backend.domains.market_forecast.services.forecast.noise import (
    MIN_PCT,
    NON_UPLIFT_KINDS,
    period_band,
    within_noise,
)
from juli_backend.domains.market_forecast.services.forecast.triggers import LeverForecast
from juli_backend.features.market.models.market import (
    RAW_ORIGIN_CONNECTOR,
    RAW_SOURCE_KEYWORD_PAGE,
    RAW_SOURCE_MARKET_TOOL,
    MarketCategoryBand,
    MarketKeywordDemand,
    MarketKeywordMetric,
    MarketKeywordSnapshot,
    MarketListingSnapshot,
    MarketProductGroup,
    MarketUploadRaw,
)
from juli_backend.features.market.repositories.competitor_pins import (
    CompetitorOverrides,
    CompetitorPinsRepo,
)
from juli_backend.features.market.repositories.gold_groups import MarketGroupsReadRepo
from juli_backend.features.market.repositories.pinned_cards import PinnedCardsReadRepo
from juli_backend.features.market.services import (
    competitors,
    market_gold,
    market_groups,
    market_stats,
    raw_intake,
)
from juli_backend.features.market.services.keywords.dashboard import (
    DEFAULT_MIN_VOLUME,
    board,
    build_board,
)
from juli_backend.features.market.services.keywords.metrics import (
    metrics_for,
    store_records,
)

__all__ = [
    "DEFAULT_MIN_VOLUME",
    "MIN_PCT",
    "NON_UPLIFT_KINDS",
    "RAW_ORIGIN_CONNECTOR",
    "RAW_SOURCE_KEYWORD_PAGE",
    "RAW_SOURCE_MARKET_TOOL",
    "CompetitorOverrides",
    "CompetitorPinsRepo",
    "LeverForecast",
    "MarketCategoryBand",
    "MarketGroupsReadRepo",
    "MarketKeywordDemand",
    "MarketKeywordMetric",
    "MarketKeywordSnapshot",
    "MarketListingSnapshot",
    "MarketProductGroup",
    "MarketUploadRaw",
    "PinnedCardsReadRepo",
    "board",
    "build_board",
    "competitors",
    "market_gold",
    "market_groups",
    "market_stats",
    "metrics_for",
    "period_band",
    "raw_intake",
    "store_records",
    "trg",
    "within_noise",
]
