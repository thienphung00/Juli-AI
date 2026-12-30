"""TikTok API for Business (Marketing API v1.3): client: R0 reads and guarded B16 writes.

A separate app, token, host and rate limit from the TikTok Shop Partner API in the
parent package. Import callers from this package root only.
"""

from __future__ import annotations

from juli_backend.integrations.tiktok.business.client import (
    MinuteRateBucket,
    RateBucket,
    RedisRateBucket,
    TikTokBusinessAPIError,
    TikTokBusinessClient,
    TikTokBusinessThrottledError,
    TikTokBusinessTokenInvalidError,
    TikTokBusinessWriteRefusedError,
    WriteAuthorization,
    day_chunks,
    redact,
)
from juli_backend.integrations.tiktok.business.constants import (
    BASE_URL_ENV,
    ENDPOINTS,
    GMV_MAX_PROMOTION_LIVE,
    GMV_MAX_PROMOTION_PRODUCT,
    REPORT_MAX_DAYS,
    SANDBOX_BASE_URL,
    WRITE_ENDPOINTS,
)

__all__ = [
    "BASE_URL_ENV",
    "ENDPOINTS",
    "GMV_MAX_PROMOTION_LIVE",
    "GMV_MAX_PROMOTION_PRODUCT",
    "REPORT_MAX_DAYS",
    "SANDBOX_BASE_URL",
    "WRITE_ENDPOINTS",
    "MinuteRateBucket",
    "RateBucket",
    "RedisRateBucket",
    "TikTokBusinessAPIError",
    "TikTokBusinessClient",
    "TikTokBusinessThrottledError",
    "TikTokBusinessTokenInvalidError",
    "TikTokBusinessWriteRefusedError",
    "WriteAuthorization",
    "day_chunks",
    "redact",
]
