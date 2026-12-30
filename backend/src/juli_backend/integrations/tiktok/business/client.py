"""Client for TikTok API for Business (Marketing API v1.3): R0 reads, B16 guarded writes.

- Auth: the advertiser grant's long-term token in the ``Access-Token`` header.
- Envelope ``{code, message, request_id, data}``; ``code != 0`` raises
  :class:`TikTokBusinessAPIError` carrying ``request_id``.
- Throttle ``40100``: wait 5 minutes (QPM) and retry once; a second ``40100``
  is the daily cap (QPD), raised as :class:`TikTokBusinessThrottledError` with
  ``retry_at`` = next 00:00 UTC, so a worker never sleeps for hours.
- "Access token is invalid" (revoked or replaced token) raises
  :class:`TikTokBusinessTokenInvalidError`.
- Logs carry the path, the code and the redacted advertiser id; never the token.
- A per-app bucket per endpoint (``ratelimit:tiktok_business:{endpoint}``)
  keeps the app under its per-minute limits.

GET arrays and objects go as JSON strings in the query (documented encoding).

Writes (B16) are POST JSON bodies. A write needs a :class:`WriteAuthorization` or a client whose
host is exactly ``SANDBOX_BASE_URL``; otherwise it raises before any HTTP call. A write is never
retried: throttle and transport errors are raised. Logs carry path, code and request_id only.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import requests

from juli_backend.integrations.tiktok.business import constants as c

logger = logging.getLogger(__name__)

JSON = dict[str, Any]


class TikTokBusinessAPIError(Exception):
    """A Business API answer with ``code != 0`` (or a transport failure, code 0)."""

    def __init__(self, code: int, message: str, request_id: str | None = None) -> None:
        self.code = code
        self.message = message
        self.request_id = request_id
        super().__init__(f"[{code}] {message} (request_id={request_id})")

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.code, self.message, self.request_id))


class TikTokBusinessWriteRefusedError(Exception):
    """A write was refused by the guard before any HTTP call."""


@dataclass(frozen=True)
class WriteAuthorization:
    """The production-write grant a write method accepts (built from B15's capability marker).

    ``integrations`` cannot import ``services``, so the execution layer passes the resolver's marker
    through :meth:`from_marker`; nothing else builds one.
    """

    authorization_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.authorization_id, str) or not self.authorization_id:
            raise TikTokBusinessWriteRefusedError("authorization_id is required")

    @classmethod
    def from_marker(cls, marker: Mapping[str, Any] | None) -> WriteAuthorization:
        if not isinstance(marker, Mapping) or marker.get("capability") != "production_write":
            raise TikTokBusinessWriteRefusedError("not a production_write capability")
        return cls(authorization_id=marker.get("authorization_id") or "")


class TikTokBusinessThrottledError(TikTokBusinessAPIError):
    """``40100`` again after the 5-minute wait: the daily cap; retry after ``retry_at``."""

    retry_at: dt.datetime | None = None


class TikTokBusinessTokenInvalidError(TikTokBusinessAPIError):
    """The advertiser token was revoked or replaced: the seller must connect again."""


def redact(value: object) -> str:
    """Last four characters only: enough to tell ids apart in a log, never the whole id."""
    text = str(value or "")
    return f"…{text[-4:]}" if len(text) > 4 else "…"


def next_utc_midnight(now: dt.datetime) -> dt.datetime:
    day = now.astimezone(dt.UTC).date() + dt.timedelta(days=1)
    return dt.datetime.combine(day, dt.time.min, tzinfo=dt.UTC)


def day_chunks(
    start: dt.date, end: dt.date, max_days: int = c.REPORT_MAX_DAYS
) -> list[tuple[dt.date, dt.date]]:
    """Inclusive ``[start, end]`` split into windows of at most ``max_days`` days."""
    if end < start:
        return []
    chunks: list[tuple[dt.date, dt.date]] = []
    cursor = start
    while cursor <= end:
        stop = min(end, cursor + dt.timedelta(days=max_days - 1))
        chunks.append((cursor, stop))
        cursor = stop + dt.timedelta(days=1)
    return chunks


class RateBucket(Protocol):
    def acquire(self, endpoint: str) -> None: ...


class MinuteRateBucket:
    """In-process per-minute bucket per endpoint; waits for the next window when full."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self._windows: dict[str, tuple[float, int]] = {}

    def acquire(self, endpoint: str) -> None:
        limit = c.GMV_MAX_REPORT_QPM if endpoint == "gmv_max_report" else c.APP_QPM
        now = self._clock()
        start, count = self._windows.get(endpoint, (now, 0))
        if now - start >= 60:
            start, count = now, 0
        if count >= limit:
            self._sleep(60 - (now - start))
            start, count = self._clock(), 0
        self._windows[endpoint] = (start, count + 1)


class RedisRateBucket:
    """The per-app bucket shared by every worker: key ``ratelimit:tiktok_business:{endpoint}``."""

    KEY = "ratelimit:tiktok_business:{endpoint}"

    def __init__(self, redis_client: Any, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self._redis = redis_client
        self._sleep = sleep

    def acquire(self, endpoint: str) -> None:
        limit = c.GMV_MAX_REPORT_QPM if endpoint == "gmv_max_report" else c.APP_QPM
        key = self.KEY.format(endpoint=endpoint)
        while True:
            # One MULTI: SET NX EX opens the minute window with its TTL and INCR counts in it,
            # so the key can never be left without an expiry (the repo's SET NX EX pattern).
            with self._redis.pipeline(transaction=True) as pipe:
                pipe.set(key, 0, nx=True, ex=60)
                pipe.incr(key)
                _, count = pipe.execute()
            if int(count) <= limit:
                return
            ttl = int(self._redis.ttl(key) or 1)
            self._sleep(max(ttl, 1))


class TikTokBusinessClient:
    """Business API client for one advertiser grant: reads, plus guarded writes."""

    def __init__(
        self,
        access_token: str,
        *,
        base_url: str | None = None,
        http: Any | None = None,
        bucket: RateBucket | None = None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
        timeout: float = 30.0,
    ) -> None:
        if not access_token:
            raise ValueError("access_token is required")
        self._token = access_token
        raw_base = base_url or c.DEFAULT_BASE_URL
        # The write guard compares the base AS GIVEN to the pinned sandbox value: no normalising.
        self._sandbox = raw_base == c.SANDBOX_BASE_URL
        self._base = raw_base.rstrip("/") + c.API_PREFIX
        self._http = http or requests.Session()
        self._bucket: RateBucket = bucket or MinuteRateBucket(sleep=sleep)
        self._sleep = sleep
        self._now = now
        self._timeout = timeout

    # -- transport ---------------------------------------------------------

    def get(
        self, endpoint: str, params: Mapping[str, Any], *, advertiser_id: str | None = None
    ) -> JSON:
        """One GET of a mapped endpoint; returns ``data``. Only ``ENDPOINTS`` names are callable."""
        method, path = c.ENDPOINTS[endpoint]
        if method != "GET":  # pragma: no cover - the map is GET-only (tested)
            raise ValueError(f"{endpoint} is not a read")
        query = {k: _encode(v) for k, v in params.items() if v is not None}
        for attempt in (1, 2):
            self._bucket.acquire(endpoint)
            body = self._request(path, query, advertiser_id=advertiser_id)
            code = int(body.get("code", 0) or 0)
            if code == 0:
                data = body.get("data")
                return data if isinstance(data, dict) else {}
            message = str(body.get("message") or "")
            request_id = body.get("request_id")
            logger.warning(
                "tiktok_business_api_error",
                extra={
                    "path": path,
                    "code": code,
                    "request_id": request_id,
                    "advertiser": redact(advertiser_id),
                    "attempt": attempt,
                },
            )
            if code == c.THROTTLE_CODE:
                if attempt == 1:
                    self._sleep(c.THROTTLE_WAIT_SECONDS)
                    continue
                err = TikTokBusinessThrottledError(code, message, request_id)
                err.retry_at = next_utc_midnight(self._now())
                raise err
            if c.TOKEN_INVALID_MESSAGE in message.lower():
                raise TikTokBusinessTokenInvalidError(code, message, request_id)
            raise TikTokBusinessAPIError(code, message, request_id)
        raise AssertionError("unreachable")  # pragma: no cover

    def _request(self, path: str, query: Mapping[str, str], *, advertiser_id: str | None) -> JSON:
        try:
            resp = self._http.get(
                self._base + path,
                params=dict(query),
                headers={"Access-Token": self._token, "Content-Type": "application/json"},
                timeout=self._timeout,
            )
            body = resp.json()
        except (requests.RequestException, ValueError) as exc:
            logger.warning(
                "tiktok_business_transport_failed",
                extra={
                    "path": path,
                    "advertiser": redact(advertiser_id),
                    "error": type(exc).__name__,
                },
            )
            raise TikTokBusinessAPIError(0, "TikTok Business request failed") from exc
        if not isinstance(body, dict):
            raise TikTokBusinessAPIError(0, "TikTok Business response is not an object")
        return body

    # -- guarded writes (B16) ------------------------------------------------

    def _is_sandbox(self) -> bool:
        return self._sandbox

    def _write(
        self,
        endpoint: str,
        body: JSON,
        *,
        advertiser_id: str,
        authorization: WriteAuthorization | None,
    ) -> JSON:
        """One POST of a mapped write; guard first, no retry. Returns ``data``."""
        if not (isinstance(authorization, WriteAuthorization) or self._is_sandbox()):
            logger.warning("tiktok_business_write_refused", extra={"endpoint": endpoint})
            raise TikTokBusinessWriteRefusedError(
                f"{endpoint}: needs the production-write capability or the sandbox host"
            )
        _, path = c.WRITE_ENDPOINTS[endpoint]
        self._bucket.acquire(endpoint)
        try:
            resp = self._http.post(
                self._base + path,
                json=body,
                headers={"Access-Token": self._token, "Content-Type": "application/json"},
                timeout=self._timeout,
            )
            answer = resp.json()
        except (requests.RequestException, ValueError) as exc:
            logger.warning(
                "tiktok_business_write_transport_failed",
                extra={"path": path, "error": type(exc).__name__},
            )
            raise TikTokBusinessAPIError(0, "TikTok Business write failed") from exc
        if not isinstance(answer, dict):
            raise TikTokBusinessAPIError(0, "TikTok Business response is not an object")
        code = int(answer.get("code", 0) or 0)
        request_id = answer.get("request_id")
        logger.info(
            "tiktok_business_write",
            extra={"path": path, "code": code, "request_id": request_id},
        )
        if code == 0:
            data = answer.get("data")
            return data if isinstance(data, dict) else {}
        message = str(answer.get("message") or "")
        if code == c.THROTTLE_CODE:
            err = TikTokBusinessThrottledError(code, message, request_id)
            err.retry_at = next_utc_midnight(self._now())
            raise err
        if c.TOKEN_INVALID_MESSAGE in message.lower():
            raise TikTokBusinessTokenInvalidError(code, message, request_id)
        raise TikTokBusinessAPIError(code, message, request_id)

    def gmv_max_update(
        self,
        advertiser_id: str,
        campaign_id: str,
        *,
        budget: float | None = None,
        roas_bid: float | None = None,
        authorization: WriteAuthorization | None = None,
    ) -> JSON:
        """Update a GMV Max campaign's daily budget and/or ROI target (``roas_bid``)."""
        fields = {"budget": budget, "roas_bid": roas_bid}
        changes = {k: v for k, v in fields.items() if v is not None}
        if not changes:
            raise ValueError("gmv_max_update needs budget or roas_bid")
        return self._write(
            "gmv_max_campaign_update",
            {"advertiser_id": advertiser_id, "campaign_id": campaign_id, **changes},
            advertiser_id=advertiser_id,
            authorization=authorization,
        )

    def campaign_status(
        self,
        advertiser_id: str,
        campaign_ids: Sequence[str],
        operation_status: str,
        *,
        authorization: WriteAuthorization | None = None,
    ) -> JSON:
        """Turn 1-20 campaigns ENABLE or DISABLE. DELETE is refused."""
        if operation_status not in c.WRITE_STATUSES:
            raise ValueError("operation_status must be ENABLE or DISABLE")
        if not 1 <= len(campaign_ids) <= c.WRITE_BATCH_MAX:
            raise ValueError(f"campaign_ids takes 1-{c.WRITE_BATCH_MAX} ids")
        return self._write(
            "campaign_status_update",
            {
                "advertiser_id": advertiser_id,
                "campaign_ids": list(campaign_ids),
                "operation_status": operation_status,
            },
            advertiser_id=advertiser_id,
            authorization=authorization,
        )

    def campaign_update(
        self,
        advertiser_id: str,
        campaign_id: str,
        *,
        budget: float,
        authorization: WriteAuthorization | None = None,
    ) -> JSON:
        """Update a manual campaign's budget."""
        return self._write(
            "campaign_update",
            {"advertiser_id": advertiser_id, "campaign_id": campaign_id, "budget": budget},
            advertiser_id=advertiser_id,
            authorization=authorization,
        )

    def adgroup_budget_update(
        self,
        advertiser_id: str,
        budgets: Sequence[Mapping[str, Any]],
        *,
        authorization: WriteAuthorization | None = None,
    ) -> JSON:
        """Set the lifetime budget of 1-20 ad groups (``budget[]`` of ``{adgroup_id, budget}``)."""
        if not 1 <= len(budgets) <= c.WRITE_BATCH_MAX:
            raise ValueError(f"budgets takes 1-{c.WRITE_BATCH_MAX} rows")
        rows = [{"adgroup_id": b["adgroup_id"], "budget": b["budget"]} for b in budgets]
        return self._write(
            "adgroup_budget_update",
            {"advertiser_id": advertiser_id, "budget": rows},
            advertiser_id=advertiser_id,
            authorization=authorization,
        )

    def _pages(
        self, endpoint: str, params: Mapping[str, Any], *, page_size: int, advertiser_id: str
    ) -> Iterator[JSON]:
        page = 1
        while page <= c.MAX_PAGES:
            data = self.get(
                endpoint,
                {**params, "page": page, "page_size": page_size},
                advertiser_id=advertiser_id,
            )
            rows = data.get("list") or []
            yield from (r for r in rows if isinstance(r, dict))
            info = data.get("page_info") or {}
            total_page = int(info.get("total_page") or 1)
            if page >= total_page or not rows:
                return
            page += 1
        raise TikTokBusinessAPIError(0, f"{endpoint}: more than {c.MAX_PAGES} pages")

    # -- endpoints (read-only) ---------------------------------------------

    def advertiser_info(self, advertiser_ids: Sequence[str]) -> list[JSON]:
        data = self.get(
            "advertiser_info",
            {"advertiser_ids": list(advertiser_ids), "fields": list(c.ADVERTISER_INFO_FIELDS)},
            advertiser_id=advertiser_ids[0] if advertiser_ids else None,
        )
        return [r for r in data.get("list") or [] if isinstance(r, dict)]

    def campaigns(self, advertiser_id: str) -> list[JSON]:
        return list(
            self._pages(
                "campaign_get",
                {"advertiser_id": advertiser_id},
                page_size=c.CAMPAIGN_PAGE_SIZE,
                advertiser_id=advertiser_id,
            )
        )

    def gmv_max_store_ids(self, advertiser_id: str) -> list[str]:
        """Stores whose exclusive GMV Max ad account is this advertiser (for ``store_ids``)."""
        data = self.get(
            "gmv_max_store_list", {"advertiser_id": advertiser_id}, advertiser_id=advertiser_id
        )
        ids: list[str] = []
        for store in data.get("store_list") or []:
            if not isinstance(store, dict):
                continue
            exclusive = store.get("exclusive_authorized_advertiser_info") or {}
            if str(exclusive.get("advertiser_id") or "") == str(advertiser_id) and store.get(
                "store_id"
            ):
                ids.append(str(store["store_id"]))
        return ids

    def integrated_report(self, advertiser_id: str, start: dt.date, end: dt.date) -> list[JSON]:
        """Auction (non-GMV-Max) ads per campaign x day; 30-day windows, pages of 1000."""
        rows: list[JSON] = []
        for lo, hi in day_chunks(start, end):
            rows.extend(
                self._pages(
                    "integrated_report",
                    {
                        "advertiser_id": advertiser_id,
                        "report_type": "BASIC",
                        "data_level": "AUCTION_CAMPAIGN",
                        "dimensions": ["campaign_id", "stat_time_day"],
                        "metrics": list(c.INTEGRATED_METRICS),
                        "start_date": lo.isoformat(),
                        "end_date": hi.isoformat(),
                    },
                    page_size=c.REPORT_PAGE_SIZE,
                    advertiser_id=advertiser_id,
                )
            )
        return rows

    def gmv_max_report(
        self,
        advertiser_id: str,
        store_ids: Sequence[str],
        start: dt.date,
        end: dt.date,
        *,
        promotion_type: str,
    ) -> list[JSON]:
        """GMV Max per campaign x day (PRODUCT or LIVE), 30-day windows, pages of 1000."""
        rows: list[JSON] = []
        for lo, hi in day_chunks(start, end):
            rows.extend(
                self._pages(
                    "gmv_max_report",
                    {
                        "advertiser_id": advertiser_id,
                        "store_ids": list(store_ids),
                        "dimensions": ["campaign_id", "stat_time_day"],
                        "metrics": list(c.GMV_MAX_CAMPAIGN_METRICS),
                        "filtering": {"gmv_max_promotion_types": [promotion_type]},
                        "start_date": lo.isoformat(),
                        "end_date": hi.isoformat(),
                    },
                    page_size=c.GMV_MAX_PAGE_SIZE,
                    advertiser_id=advertiser_id,
                )
            )
        return rows

    def gmv_max_spu_report(
        self,
        advertiser_id: str,
        store_ids: Sequence[str],
        campaign_ids: Sequence[str],
        start: dt.date,
        end: dt.date,
    ) -> list[JSON]:
        """GMV Max per campaign x SPU (``item_group_id``) x day; ``campaign_ids`` by 100."""
        rows: list[JSON] = []
        ids = list(campaign_ids)
        for i in range(0, len(ids), c.GMV_MAX_SPU_CAMPAIGN_BATCH):
            batch = ids[i : i + c.GMV_MAX_SPU_CAMPAIGN_BATCH]
            for lo, hi in day_chunks(start, end):
                rows.extend(
                    self._pages(
                        "gmv_max_report",
                        {
                            "advertiser_id": advertiser_id,
                            "store_ids": list(store_ids),
                            "dimensions": ["campaign_id", "item_group_id", "stat_time_day"],
                            "metrics": list(c.GMV_MAX_SPU_METRICS),
                            "filtering": {"campaign_ids": batch},
                            "start_date": lo.isoformat(),
                            "end_date": hi.isoformat(),
                        },
                        page_size=c.GMV_MAX_PAGE_SIZE,
                        advertiser_id=advertiser_id,
                    )
                )
        return rows


def _encode(value: Any) -> str:
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(list(value) if isinstance(value, tuple) else value, separators=(",", ":"))
    return str(value)
