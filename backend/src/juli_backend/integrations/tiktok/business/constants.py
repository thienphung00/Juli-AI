"""TikTok API for Business (Marketing API v1.3): the read-only endpoint map (R0).

Every endpoint Juli calls on the Business API is named here, with its HTTP method.
R0 reads only (D471): ``ENDPOINTS`` holds no write path, and the test
``test_endpoint_map_is_read_only`` keeps it so. Paths are relative to
``{base_url}/open_api/v1.3``. Shapes: ``fasttrack-notes/batch-1211-tiktok-business-api/
corpus-notes.md`` (the TikTok for Business docs corpus) and DESIGN.md §2.
"""

from __future__ import annotations

from typing import Final

DEFAULT_BASE_URL: Final = "https://business-api.tiktok.com"
API_PREFIX: Final = "/open_api/v1.3"

#: The Business API sandbox host (corpus-notes: ``https://sandbox-ads.tiktok.com/open_api``). The
#: write guard compares the client's resolved host to this pinned value exactly; the configurable
#: base URL never counts as the sandbox.
SANDBOX_BASE_URL: Final = "https://sandbox-ads.tiktok.com"

#: The env name that overrides the host (tests, a future sandbox); never a secret.
BASE_URL_ENV: Final = "TIKTOK_BUSINESS_API_BASE_URL"

ADVERTISER_INFO_PATH: Final = "/advertiser/info/"
CAMPAIGN_GET_PATH: Final = "/campaign/get/"
INTEGRATED_REPORT_PATH: Final = "/report/integrated/get/"
GMV_MAX_REPORT_PATH: Final = "/gmv_max/report/get/"
#: Read only to fill ``store_ids`` of the GMV Max report for an already-linked
#: advertiser; it never links a shop (no store/list auto-link in R0).
GMV_MAX_STORE_LIST_PATH: Final = "/gmv_max/store/list/"

#: name -> (method, path). GET only: Juli reads ads data and never changes it in R0.
ENDPOINTS: Final[dict[str, tuple[str, str]]] = {
    "advertiser_info": ("GET", ADVERTISER_INFO_PATH),
    "campaign_get": ("GET", CAMPAIGN_GET_PATH),
    "integrated_report": ("GET", INTEGRATED_REPORT_PATH),
    "gmv_max_report": ("GET", GMV_MAX_REPORT_PATH),
    "gmv_max_store_list": ("GET", GMV_MAX_STORE_LIST_PATH),
}

#: name -> (method, path). The ads writes B16 allows, kept apart from the GET-only ``ENDPOINTS``.
#: Left out on purpose: campaign create, ``/gmv_max/exclusive_authorization/create/``, every
#: ``*/delete/``, the ``DELETE`` status, ``/bc/*``, ``/file/*``, ``/creative/*`` (a test pins it).
WRITE_ENDPOINTS: Final[dict[str, tuple[str, str]]] = {
    "gmv_max_campaign_update": ("POST", "/campaign/gmv_max/update/"),
    "campaign_status_update": ("POST", "/campaign/status/update/"),
    "campaign_update": ("POST", "/campaign/update/"),
    "adgroup_budget_update": ("POST", "/adgroup/budget/update/"),
}
#: ``/campaign/status/update/`` takes 1-20 ids; ``/adgroup/budget/update/`` takes 1-20 rows.
WRITE_BATCH_MAX: Final = 20
WRITE_STATUSES: Final = ("ENABLE", "DISABLE")

#: Throttled (QPS/QPM/QPD exceeded). The only numeric code the docs list.
THROTTLE_CODE: Final = 40100
#: QPM breach: wait five minutes, then retry once.
THROTTLE_WAIT_SECONDS: Final = 300
#: The answer to a revoked or replaced advertiser token (no numeric code is documented).
TOKEN_INVALID_MESSAGE: Final = "access token is invalid"

#: ``/report/integrated/get/`` with ``stat_time_day`` covers at most 30 days a call.
REPORT_MAX_DAYS: Final = 30
REPORT_PAGE_SIZE: Final = 1000
GMV_MAX_PAGE_SIZE: Final = 1000
CAMPAIGN_PAGE_SIZE: Final = 1000
#: The SPU-level GMV Max report needs ``campaign_ids`` (at most 100 a call).
GMV_MAX_SPU_CAMPAIGN_BATCH: Final = 100
#: Guard against a pager that never ends (a response with a wrong ``total_page``).
MAX_PAGES: Final = 200

#: Per-app limits (Basic tier), per minute. ``/gmv_max/report/get/`` has its own.
APP_QPM: Final = 600
GMV_MAX_REPORT_QPM: Final = 240

GMV_MAX_PROMOTION_PRODUCT: Final = "PRODUCT"
GMV_MAX_PROMOTION_LIVE: Final = "LIVE"

INTEGRATED_METRICS: Final = (
    "spend",
    "impressions",
    "clicks",
    "onsite_shopping",
    "total_onsite_shopping_value",
    "onsite_shopping_roas",
)
GMV_MAX_CAMPAIGN_METRICS: Final = (
    "cost",
    "net_cost",
    "orders",
    "cost_per_order",
    "gross_revenue",
    "roi",
    "roas_bid",
    "campaign_name",
)
GMV_MAX_SPU_METRICS: Final = ("cost", "orders", "gross_revenue", "roi")
ADVERTISER_INFO_FIELDS: Final = ("advertiser_id", "name", "currency", "timezone", "status")
