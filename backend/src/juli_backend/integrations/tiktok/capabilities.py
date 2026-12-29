"""Merchant capability constants and transport allowlists for P2-A1."""

from __future__ import annotations

import re
from enum import Enum

from juli_backend.integrations.tiktok.constants import (
    AFFILIATE_ORDERS_SEARCH_PATH,
    ANALYTICS_BESTSELLING_PRODUCTS_PATH,
    ANALYTICS_BESTSELLING_VIDEOS_PATH,
    ANALYTICS_LIVE_OVERVIEW_PERFORMANCE_PATH,
    ANALYTICS_LIVE_PERFORMANCE_LIST_PATH,
    ANALYTICS_SHOP_PERFORMANCE_PATH,
    ANALYTICS_SHOP_PRODUCTS_PERFORMANCE_PATH,
    ANALYTICS_SHOP_SKUS_PERFORMANCE_PATH,
    ANALYTICS_SHOP_VIDEOS_BATCH_PERFORMANCE_PATH,
    ANALYTICS_SHOP_VIDEOS_PERFORMANCE_PATH,
    AUTHORIZED_SHOPS_PATH,
    CANCELLATION_SEARCH_PATH,
    CREATOR_CONTENT_DETAILS_PATH,
    EVENT_WEBHOOKS_PATH,
    FINANCE_STATEMENTS_PATH,
    FINANCE_UNSETTLED_ORDERS_PATH,
    INVENTORY_SEARCH_PATH,
    MARKETPLACE_CREATORS_SEARCH_PATH,
    ORDER_DETAIL_PATH,
    ORDER_SEARCH_PATH,
    PRODUCT_DIAGNOSE_OPTIMIZE_PATH,
    PRODUCT_SEARCH_202502_PATH,
    PRODUCT_SEARCH_PATH,
    PROMOTION_ACTIVITIES_SEARCH_PATH,
    PROMOTION_COUPONS_SEARCH_PATH,
    RETURN_SEARCH_PATH,
)


class MerchantCapability(str, Enum):
    """TikTok merchant transport capability."""

    PRODUCTION_READ = "production_read"
    SANDBOX_WRITE = "sandbox_write"
    #: Fast track P61-B (D71.2): a seller's own shop, written through the
    #: ADR-085 production write path. Every gate is above this layer; this
    #: layer only says which requests such a client may sign.
    PRODUCTION_WRITE = "production_write"


# Layer 1 production-read POST search endpoints (verified in contract-collection.md).
PRODUCTION_READ_POST_PATHS: frozenset[str] = frozenset(
    {
        ORDER_SEARCH_PATH,
        PRODUCT_SEARCH_PATH,
        RETURN_SEARCH_PATH,
        CANCELLATION_SEARCH_PATH,
        INVENTORY_SEARCH_PATH,
        MARKETPLACE_CREATORS_SEARCH_PATH,
        # Diagnose-optimize is a POST but a pure scoring call: it returns
        # diagnoses for a candidate title/description/images and mutates
        # nothing on the product (ADR-090 d.3). Exact path only.
        PRODUCT_DIAGNOSE_OPTIMIZE_PATH,
        # Read-only promotion searches for the shop optimization report
        # (ADR-106 amendment 4). Exact POST paths; they list activities and
        # coupons and mutate nothing. ADR-090 d.2 recorded Search Activities as
        # unverified live -- this is the attempt, run by the owner in live mode.
        PROMOTION_ACTIVITIES_SEARCH_PATH,
        PROMOTION_COUPONS_SEARCH_PATH,
        # P101 W0 probe gaps (p101-w0-probe-docs.md §F): the newer product search (202502),
        # and the affiliate order search the TikTok mapper reads for affiliate_commission.
        # Both are pure searches, exact paths only.
        PRODUCT_SEARCH_202502_PATH,
        AFFILIATE_ORDERS_SEARCH_PATH,
    }
)

# Layer 1 production-read GET endpoints (exact paths).
PRODUCTION_READ_GET_EXACT: frozenset[str] = frozenset(
    {
        AUTHORIZED_SHOPS_PATH,
        ORDER_DETAIL_PATH,
        CREATOR_CONTENT_DETAILS_PATH,
        FINANCE_STATEMENTS_PATH,
        # Analytics wire set (#424/#425/#468) — GET only; A-26/A-27 / A-30 / A-35 excluded.
        ANALYTICS_SHOP_SKUS_PERFORMANCE_PATH,
        ANALYTICS_SHOP_PRODUCTS_PERFORMANCE_PATH,
        ANALYTICS_SHOP_PERFORMANCE_PATH,
        ANALYTICS_BESTSELLING_PRODUCTS_PATH,
        ANALYTICS_BESTSELLING_VIDEOS_PATH,
        ANALYTICS_LIVE_PERFORMANCE_LIST_PATH,  # A-28 live grain for ETL (#425)
        ANALYTICS_LIVE_OVERVIEW_PERFORMANCE_PATH,  # A-29 overview for backfill (#468)
        # Shop video list (carries each video's products), report enrichment.
        ANALYTICS_SHOP_VIDEOS_PERFORMANCE_PATH,
        # Get Shop Videos Performance Details 202609 (batch, GET, analytics only):
        # replaces the per-video details pattern below (changelog 2026-09-28).
        ANALYTICS_SHOP_VIDEOS_BATCH_PERFORMANCE_PATH,
        # P101 W0 probe gaps: unsettled orders (finance, read-only) and the shop's webhook
        # subscription list (read-only; confirms which events are registered).
        FINANCE_UNSETTLED_ORDERS_PATH,
        EVENT_WEBHOOKS_PATH,
    }
)

# Layer 1 production-read GET path patterns (dynamic segments).
PRODUCTION_READ_GET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^/product/\d+/products/\d+$"),
    # A-23/A-24 SEO reads (issue #1189, ADR-068 amendment). Both are pure
    # reads that mutate nothing, both were already trusted for the sandbox
    # merchant, and `docs/integrations/tiktok_api/endpoints.md` lists them as
    # Optimize Product workflow steps. Their absence here meant the playbook
    # offered the model `get_seo_keywords` while this guard rejected the call
    # before signing -- a real agent run died on `TransportGuardError`, found
    # by the #1124 live smoke once #1188 let runs execute at all.
    re.compile(r"^/product/\d+/products/seo_words$"),
    re.compile(r"^/product/\d+/products/suggestions$"),
    # Listing-quality diagnoses read for the Optimize Product catalog scan
    # (same precedent as seo_words/suggestions above): a pure GET that
    # mutates nothing.
    re.compile(r"^/product/\d+/products/diagnoses$"),
    re.compile(r"^/affiliate_seller/\d+/marketplace_creators/[^/]+$"),
    # A-31 SKU performance detail
    re.compile(r"^/analytics/\d+/shop_skus/[^/]+/performance$"),
    # A-33 product performance detail
    re.compile(r"^/analytics/\d+/shop_products/[^/]+/performance$"),
    # A-37 shop performance per hour
    re.compile(r"^/analytics/\d+/shop/performance/\d{4}-\d{2}-\d{2}/performance_per_hour$"),
    # Shop video / LIVE product performance (GET, analytics only): one video's
    # or one LIVE session's per-product numbers for the optimization report.
    re.compile(r"^/analytics/\d+/shop_videos/[^/]+/products/performance$"),
    # Shop video performance details 202509 (GET, analytics only): one video's daily
    # product impressions / clicks / GMV for the 30-vs-30 video ranking (P8-B).
    # Retiring by 2026-12-28; only the batch adapter's scope fallback calls it.
    re.compile(r"^/analytics/\d+/shop_videos/[^/]+/performance$"),
    re.compile(r"^/analytics/\d+/shop/[^/]+/products_performance$"),
    # A-25 Get Promotion Activity (production-read)
    re.compile(r"^/promotion/\d+/activities/[^/]+$"),
    # Cost data (fast track P14-C, D24.13): one order's price detail (seller vs
    # platform deductions; scope seller.order.info) and its SKU-level finance
    # transactions (scope seller.finance.info). Pure GETs; exact versions.
    re.compile(r"^/order/202407/orders/\d+/price_detail$"),
    re.compile(r"^/finance/202501/orders/\d+/statement_transactions$"),
    # P101 W0 probe gap: one statement's transactions (scope seller.finance.info), the
    # per-statement counterpart of the per-order read above. Pure GET; exact version.
    re.compile(r"^/finance/202501/statements/\d+/statement_transactions$"),
)

# Known write path patterns — used by CI/static checks.
WRITE_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"/inventory/update$"),
    re.compile(r"/images/upload$"),
    re.compile(r"/packages/combine$"),
    re.compile(r"/packages/\d+/ship$"),
    re.compile(r"/packages/ship$"),
    re.compile(r"/orders/\d+/split$"),
    re.compile(r"/packages/\d+/uncombine$"),
    re.compile(r"/cancellations/\d+/(approve|reject)$"),
    re.compile(r"/returns/\d+/(approve|reject)$"),
    re.compile(r"/deactivate$"),
    re.compile(r"/activate$"),
    re.compile(r"/packages/sync$"),
    re.compile(r"^/product/\d+/products$"),
    re.compile(r"^/promotion/\d+/activities$"),
    re.compile(r"^/promotion/\d+/activities/\d+/products$"),
    re.compile(r"/products/\d+/partial_edit$"),
    re.compile(r"/activities/\d+/republish$"),
    re.compile(r"^/promotion/\d+/coupons$"),
    re.compile(r"/prices/update$"),
)

# Layer 2 sandbox write-validation allowlist (method, path regex).
SANDBOX_ALLOWED_REQUESTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("POST", re.compile(r"^/product/\d+/inventory/search$")),
    ("POST", re.compile(r"^/product/\d+/products/\d+/inventory/update$")),
    ("POST", re.compile(r"^/product/\d+/products$")),
    ("PUT", re.compile(r"^/product/\d+/products/\d+$")),
    ("POST", re.compile(r"^/product/\d+/images/upload$")),
    ("POST", re.compile(r"^/product/\d+/files/upload$")),
    ("POST", re.compile(r"^/fulfillment/\d+/packages/combine$")),
    ("POST", re.compile(r"^/fulfillment/\d+/packages/\d+/ship$")),
    ("POST", re.compile(r"^/fulfillment/\d+/packages/ship$")),
    ("POST", re.compile(r"^/fulfillment/\d+/orders/\d+/split$")),
    ("POST", re.compile(r"^/fulfillment/\d+/packages/\d+/uncombine$")),
    ("POST", re.compile(r"^/return_refund/\d+/cancellations/\d+/approve$")),
    ("POST", re.compile(r"^/return_refund/\d+/cancellations/\d+/reject$")),
    ("POST", re.compile(r"^/return_refund/\d+/returns/\d+/approve$")),
    ("POST", re.compile(r"^/return_refund/\d+/returns/\d+/reject$")),
    ("POST", re.compile(r"^/supply_chain/\d+/packages/sync$")),
    ("POST", re.compile(r"^/promotion/\d+/activities$")),
    # Read-only searches (ADR-106 amendment 4; ADR-090 d.2 -- Search Activities
    # was unverified live, this is the attempt). Exact paths, no mutation.
    ("POST", re.compile(r"^/promotion/202309/activities/search$")),
    ("POST", re.compile(r"^/promotion/202406/coupons/search$")),
    ("PUT", re.compile(r"^/promotion/\d+/activities/\d+$")),
    ("PUT", re.compile(r"^/promotion/\d+/activities/\d+/products$")),
    ("POST", re.compile(r"^/promotion/\d+/activities/\d+/deactivate$")),
    # P101 W0 (p101-w0-probe-docs.md §A, §F): the 202509 partial listing edit and the 202607
    # republish of an expired (< 7 days) promotion activity. Exact versions.
    ("POST", re.compile(r"^/product/202509/products/\d+/partial_edit$")),
    ("POST", re.compile(r"^/promotion/202607/activities/\d+/republish$")),
    # ETL-B15 (ADR-085 amendment 2026-12-24 §1, §6): the coupon writes, sandbox first. The
    # exact 202611 version; display types are checked by the executor, not the path.
    ("POST", re.compile(r"^/promotion/202611/coupons$")),
    ("PUT", re.compile(r"^/promotion/202611/coupons/\d+$")),
    ("POST", re.compile(r"^/promotion/202611/coupons/\d+/deactivate$")),
    # Exact-version twins of the general activity entries above, so that every production
    # entry below is literally on this list (production is a strict subset, pinned by test).
    ("POST", re.compile(r"^/promotion/202309/activities$")),
    ("PUT", re.compile(r"^/promotion/202309/activities/\d+$")),
    ("PUT", re.compile(r"^/promotion/202309/activities/\d+/products$")),
    ("POST", re.compile(r"^/promotion/202309/activities/\d+/deactivate$")),
    ("POST", re.compile(r"^/product/202309/products/\d+/prices/update$")),
    # Identity read (issue #1200). A sandbox credential must be able to ask the
    # vendor which shop it actually reaches, otherwise capability binding can
    # only be verified for production-read -- and the sandbox side is precisely
    # where a mislabelled token causes an unintended production write. Pure
    # read, mutates nothing, and already allowlisted for production-read.
    ("GET", re.compile(r"^/authorization/\d+/shops$")),
    # Supporting reads used during sandbox write-validation flows.
    ("GET", re.compile(r"^/product/\d+/categories$")),
    ("GET", re.compile(r"^/product/\d+/categories/\d+/attributes$")),
    ("GET", re.compile(r"^/product/\d+/prerequisites$")),
    ("GET", re.compile(r"^/product/\d+/brands$")),
    ("GET", re.compile(r"^/product/\d+/products/\d+$")),
    ("GET", re.compile(r"^/product/\d+/products/seo_words$")),
    ("GET", re.compile(r"^/product/\d+/products/suggestions$")),
    ("GET", re.compile(r"^/product/\d+/products/diagnoses$")),
    # Scoring-only POST (ADR-090 d.3); mutates nothing on the product.
    ("POST", re.compile(r"^/product/202411/products/diagnose_optimize$")),
    ("POST", re.compile(r"^/product/\d+/products/search$")),
    ("POST", re.compile(r"^/product/\d+/products/\d+/prices/update$")),
    ("GET", re.compile(r"^/fulfillment/\d+/combinable_packages/search$")),
    ("GET", re.compile(r"^/fulfillment/\d+/packages/\d+$")),
    ("GET", re.compile(r"^/fulfillment/\d+/packages/\d+/shipping_documents$")),
    ("GET", re.compile(r"^/promotion/\d+/activities/\d+$")),
)


# Fast track P61-B (D71.2): what a production write client may sign on a
# seller's own shop -- the listing edit D13 executes (title / description /
# cover image), the image upload that stages a cover, and the reads the listing
# chain and the before/after capture make around them. Nothing else: no price
# update (D13: price is a recommendation only, and Juli never reverts a price),
# no product create, no inventory, fulfillment, return or promotion write. Each
# entry is also on `SANDBOX_ALLOWED_REQUESTS`; production is a strict subset.
PRODUCTION_WRITE_ALLOWED_REQUESTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("GET", re.compile(r"^/product/\d+/products/\d+$")),
    ("GET", re.compile(r"^/product/\d+/products/seo_words$")),
    ("GET", re.compile(r"^/product/\d+/products/suggestions$")),
    ("PUT", re.compile(r"^/product/\d+/products/\d+$")),
    ("POST", re.compile(r"^/product/\d+/images/upload$")),
    # P101 W0: the partial listing edit is the same D13 listing write (title / description /
    # cover) under the same D71 write flag and ADR-085 path, so it rides the existing gating.
    # The promotion republish (202607) is deliberately NOT here: production has no promotion
    # write at all, so it stays sandbox-only until an ADR-085 amendment opens promotions.
    ("POST", re.compile(r"^/product/202509/products/\d+/partial_edit$")),
    # ETL-B15 (ADR-085 amendment 2026-12-24 §1, accepted D626): the TikTok promotion, coupon
    # and price writes engine v3 marks W*, exact versions only, each also on the sandbox list.
    # Each is a mutation kind of its own behind the same resolver, kill switch and audit
    # (``services/execution/promotion_handlers.py``, ``price_handlers.py``); the variation
    # set rides the 202509 Partial Edit above (not the 202309 PUT, which stays the listing
    # edit's), and is not released for production yet (``write_kinds.
    # KINDS_NOT_RELEASED_FOR_PRODUCTION``). Still closed (§8): the 202607 republish, the coupon
    # display types REVIEW / CREATOR_EXCLUSIVE / LIVE / PROMO_CODE (refused by the executor),
    # affiliate (D513), gift with purchase / add-on deal, and every inventory, fulfillment
    # and return write. D13's "price is a recommendation only" no longer holds for TikTok (§5).
    ("POST", re.compile(r"^/promotion/202309/activities$")),
    ("PUT", re.compile(r"^/promotion/202309/activities/\d+$")),
    ("PUT", re.compile(r"^/promotion/202309/activities/\d+/products$")),
    ("POST", re.compile(r"^/promotion/202309/activities/\d+/deactivate$")),
    ("POST", re.compile(r"^/promotion/202611/coupons$")),
    ("PUT", re.compile(r"^/promotion/202611/coupons/\d+$")),
    ("POST", re.compile(r"^/promotion/202611/coupons/\d+/deactivate$")),
    ("POST", re.compile(r"^/product/202309/products/\d+/prices/update$")),
)


def normalize_path(path: str) -> str:
    """Normalize API path for allowlist checks."""
    normalized = path.split("?", 1)[0].rstrip("/")
    if not normalized.startswith("/"):
        normalized = f"/{normalized}"
    return normalized


def is_production_read_allowed(method: str, path: str) -> bool:
    """Return True when method/path is allowed on production-read transport."""
    normalized = normalize_path(path)
    method_upper = method.upper()

    if method_upper == "GET":
        if normalized in PRODUCTION_READ_GET_EXACT:
            return True
        return any(pattern.match(normalized) for pattern in PRODUCTION_READ_GET_PATTERNS)

    if method_upper == "POST" and normalized in PRODUCTION_READ_POST_PATHS:
        return True

    return False


def is_sandbox_write_allowed(method: str, path: str) -> bool:
    """Return True when method/path is allowed on sandbox write-validation transport."""
    normalized = normalize_path(path)
    method_upper = method.upper()
    return any(
        allowed_method == method_upper and pattern.match(normalized)
        for allowed_method, pattern in SANDBOX_ALLOWED_REQUESTS
    )


def is_production_write_allowed(method: str, path: str) -> bool:
    """Return True when method/path is allowed on a seller's production write transport."""
    normalized = normalize_path(path)
    method_upper = method.upper()
    return any(
        allowed_method == method_upper and pattern.match(normalized)
        for allowed_method, pattern in PRODUCTION_WRITE_ALLOWED_REQUESTS
    )


def path_contains_write_marker(path: str) -> bool:
    """Return True when path looks like a mutating TikTok Shop endpoint."""
    normalized = normalize_path(path)
    return any(pattern.search(normalized) for pattern in WRITE_PATH_PATTERNS)
