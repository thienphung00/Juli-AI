"""The ingest gateway and Juli Connector pairing (fast track P24, D31.3 / D31.4).

- ``schemas`` -- the request body and one strict row model per dataset.
- ``mapping`` -- pure: platform rows → Juli streams / KPIs (Shopee L1 sources).
- ``gateway`` -- validate, store raw (dedup), upsert ``platform_daily_metrics``.
- ``writers`` -- the P90 step 2 datasets with tables of their own (order lines, ad change log,
  shop health, item snapshots).
- ``order_ref`` -- the per-shop key behind ``order_ref`` (the keyed hash that replaces an order id).
- ``pairing`` -- pairing codes, scoped ingest tokens (hashed, rotating, revocable).
- ``status`` -- last ingest per dataset and the extension's drift reports.
- ``rate_limit`` -- per-shop / per-client fixed windows.
- ``shops`` -- a Shopee shop for a Juli user (no Shopee OAuth yet).
"""

from juli_backend.services.ingest import min_version
from juli_backend.services.ingest.gateway import IngestRejected, IngestResult, ingest
from juli_backend.services.ingest.mapping import (
    DATASETS,
    OVERLAY_STREAMS,
    SHOPEE_L1_TO_STREAM,
    STREAM_LABELS,
    dataset_spec,
)
from juli_backend.services.ingest.pairing import (
    PAIRING_CODE_TTL,
    ROTATION_GRACE,
    TOKEN_TTL,
    IngestPrincipal,
    IssuedCode,
    IssuedToken,
    PairingError,
    create_pairing_code,
    last_seen_by_token,
    list_tokens,
    redeem_pairing_code,
    resolve_token,
    revoke_inactive,
    revoke_token,
    rotate_token,
)
from juli_backend.services.ingest.rate_limit import (
    InMemoryRateGate,
    RateDecision,
    get_ingest_rate_gate,
    pair_limit,
    set_ingest_rate_gate,
    shop_limit,
)
from juli_backend.services.ingest.schemas import (
    MAX_BODY_BYTES,
    ConnectorEvent,
    DriftReport,
    IngestBody,
    PairRequest,
)
from juli_backend.services.ingest.shops import connect_shopee_shop
from juli_backend.services.ingest.status import (
    dataset_status,
    record_connector_event,
    record_refusal,
    report_drift,
)
from juli_backend.services.ingest.tiktok_canonical import (
    ORDER_REFETCH_ERRORS,
    CanonicalApplyResult,
    RedisRefetchQueue,
    RefetchQueue,
    TikTokCanonicalSync,
    connect_read_start,
    history_order_window,
    order_details_fetcher,
    order_search_kwargs,
    reconcile_shop,
    record_touched_days,
)
from juli_backend.services.ingest.tiktok_canonical import enabled as tiktok_canonical_enabled
from juli_backend.services.ingest.tiktok_canonical_throttle import noted_call

__all__ = [
    "ORDER_REFETCH_ERRORS",
    "CanonicalApplyResult",
    "RedisRefetchQueue",
    "RefetchQueue",
    "TikTokCanonicalSync",
    "connect_read_start",
    "history_order_window",
    "order_details_fetcher",
    "order_search_kwargs",
    "reconcile_shop",
    "record_touched_days",
    "tiktok_canonical_enabled",
    "noted_call",
    "min_version",
    "DATASETS",
    "MAX_BODY_BYTES",
    "OVERLAY_STREAMS",
    "PAIRING_CODE_TTL",
    "ROTATION_GRACE",
    "SHOPEE_L1_TO_STREAM",
    "STREAM_LABELS",
    "TOKEN_TTL",
    "ConnectorEvent",
    "DriftReport",
    "InMemoryRateGate",
    "IngestBody",
    "IngestPrincipal",
    "IngestRejected",
    "IngestResult",
    "IssuedCode",
    "IssuedToken",
    "PairRequest",
    "PairingError",
    "RateDecision",
    "connect_shopee_shop",
    "create_pairing_code",
    "dataset_spec",
    "dataset_status",
    "record_connector_event",
    "record_refusal",
    "get_ingest_rate_gate",
    "ingest",
    "list_tokens",
    "pair_limit",
    "redeem_pairing_code",
    "report_drift",
    "resolve_token",
    "last_seen_by_token",
    "revoke_inactive",
    "revoke_token",
    "rotate_token",
    "set_ingest_rate_gate",
    "shop_limit",
]
