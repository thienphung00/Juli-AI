"""R0.T4 / R0.T5: the read-only TikTok API for Business client.

No live call: every response is a synthetic fixture of the documented shape
(envelope ``{code, message, request_id, data}``, ``page_info``, ``list[]`` of
``{dimensions, metrics}``). Ids and figures are made up.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Any

import pytest

from juli_backend.integrations.tiktok.business import (
    ENDPOINTS,
    MinuteRateBucket,
    RedisRateBucket,
    TikTokBusinessAPIError,
    TikTokBusinessClient,
    TikTokBusinessThrottledError,
    TikTokBusinessTokenInvalidError,
    day_chunks,
    redact,
)

TOKEN = "synthetic-advertiser-token-abcdef"
ADV = "7000000000000000001"


class FakeResponse:
    def __init__(self, body: Any) -> None:
        self._body = body

    def json(self) -> Any:
        return self._body


class FakeHttp:
    """Records each GET and answers from a queue (or a function of the query)."""

    def __init__(self, answers: list[Any] | None = None, *, by_query: Any = None) -> None:
        self.answers = list(answers or [])
        self.by_query = by_query
        self.calls: list[dict[str, Any]] = []

    def get(
        self, url: str, *, params: dict[str, str], headers: dict[str, str], timeout: float
    ) -> FakeResponse:
        self.calls.append({"url": url, "params": params, "headers": headers})
        if self.by_query is not None:
            return FakeResponse(self.by_query(params))
        return FakeResponse(self.answers.pop(0))


def ok(data: dict[str, Any]) -> dict[str, Any]:
    return {"code": 0, "message": "OK", "request_id": "req-ok", "data": data}


def page(rows: list[dict[str, Any]], *, page_no: int, total_page: int) -> dict[str, Any]:
    return ok(
        {
            "list": rows,
            "page_info": {
                "page": page_no,
                "page_size": 1000,
                "total_number": 0,
                "total_page": total_page,
            },
        }
    )


def client(http: Any, sleeps: list[float] | None = None, **kw: Any) -> TikTokBusinessClient:
    record = sleeps if sleeps is not None else []
    return TikTokBusinessClient(
        TOKEN,
        http=http,
        sleep=record.append,
        bucket=MinuteRateBucket(clock=lambda: 0.0, sleep=record.append),
        **kw,
    )


def test_endpoint_map_is_read_only():
    assert ENDPOINTS, "the map lists the R0 reads"
    for name, (method, path) in ENDPOINTS.items():
        assert method == "GET", name
        for verb in ("create", "update", "delete", "status", "revoke", "/post", "authorize"):
            assert verb not in path, (name, path)
    assert {"advertiser_info", "campaign_get", "integrated_report", "gmv_max_report"} <= set(
        ENDPOINTS
    )
    # no TikTok Shop store/list auto-link endpoint in R0
    assert all(path != "/store/list/" for _, path in ENDPOINTS.values())


def test_business_client_sends_access_token_header_and_json_query():
    http = FakeHttp([ok({"list": [{"advertiser_id": ADV, "currency": "VND"}]})])
    rows = client(http).advertiser_info([ADV])
    assert rows == [{"advertiser_id": ADV, "currency": "VND"}]
    call = http.calls[0]
    assert call["headers"]["Access-Token"] == TOKEN
    assert call["url"].endswith("/open_api/v1.3/advertiser/info/")
    assert json.loads(call["params"]["advertiser_ids"]) == [ADV]


def test_business_client_nonzero_code_is_typed_error_with_request_id():
    http = FakeHttp(
        [{"code": 40002, "message": "Invalid param", "request_id": "req-123", "data": {}}]
    )
    with pytest.raises(TikTokBusinessAPIError) as excinfo:
        client(http).campaigns(ADV)
    assert excinfo.value.code == 40002
    assert excinfo.value.request_id == "req-123"


def test_business_client_token_invalid_is_its_own_error():
    http = FakeHttp(
        [{"code": 40105, "message": "Access token is invalid", "request_id": "r", "data": {}}]
    )
    with pytest.raises(TikTokBusinessTokenInvalidError) as excinfo:
        client(http).campaigns(ADV)
    assert excinfo.value.request_id == "r"


def test_business_client_40100_waits_five_minutes_then_retries():
    throttled = {"code": 40100, "message": "Too many requests", "request_id": "t1", "data": {}}
    http = FakeHttp([throttled, page([{"campaign_id": "1"}], page_no=1, total_page=1)])
    sleeps: list[float] = []
    rows = client(http, sleeps).campaigns(ADV)
    assert rows == [{"campaign_id": "1"}]
    assert 300 in sleeps
    assert len(http.calls) == 2


def test_business_client_second_40100_waits_until_utc_midnight():
    throttled = {"code": 40100, "message": "Too many requests", "request_id": "t2", "data": {}}
    http = FakeHttp([throttled, throttled])
    now = dt.datetime(2026, 1, 2, 15, 30, tzinfo=dt.UTC)
    with pytest.raises(TikTokBusinessThrottledError) as excinfo:
        client(http, now=lambda: now).campaigns(ADV)
    assert excinfo.value.retry_at == dt.datetime(2026, 1, 3, 0, 0, tzinfo=dt.UTC)
    assert excinfo.value.code == 40100


def test_business_client_logs_redact_token_and_advertiser(caplog):
    http = FakeHttp([{"code": 40002, "message": "bad", "request_id": "x", "data": {}}])
    caplog.set_level(logging.DEBUG)
    with pytest.raises(TikTokBusinessAPIError):
        client(http).campaigns(ADV)
    text = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    assert TOKEN not in text
    assert ADV not in text
    assert redact(ADV) in text


def test_business_client_rate_bucket_waits_when_minute_is_full():
    sleeps: list[float] = []
    bucket = MinuteRateBucket(clock=lambda: 10.0, sleep=sleeps.append)
    for _ in range(240):
        bucket.acquire("gmv_max_report")
    assert sleeps == []
    bucket.acquire("gmv_max_report")
    assert len(sleeps) == 1


def test_business_client_redis_bucket_uses_per_app_key():
    redis = MultiRedis()
    RedisRateBucket(redis, sleep=lambda s: None).acquire("integrated_report")
    assert redis.values == {"ratelimit:tiktok_business:integrated_report": 1}


class MultiRedis:
    """A Redis that records each MULTI block: the window must get its TTL in the same
    transaction as the count, so a lost EXPIRE can never leave a key that never expires."""

    def __init__(self) -> None:
        self.values: dict[str, int] = {}
        self.ttls: dict[str, int] = {}
        self.blocks: list[list[str]] = []

    def pipeline(self, transaction: bool = True) -> MultiRedis.Pipe:
        assert transaction is True
        return MultiRedis.Pipe(self)

    def ttl(self, key: str) -> int:
        return self.ttls.get(key, -1)

    def incr(self, key: str) -> int:
        raise AssertionError("a bare INCR outside MULTI")

    def expire(self, key: str, seconds: int) -> None:
        raise AssertionError("a separate EXPIRE outside MULTI")

    class Pipe:
        def __init__(self, redis: MultiRedis) -> None:
            self.redis = redis
            self.ops: list[tuple[str, str, int | None]] = []

        def __enter__(self) -> MultiRedis.Pipe:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def set(self, key: str, value: int, *, nx: bool, ex: int) -> MultiRedis.Pipe:
            assert nx is True
            self.ops.append(("set", key, ex))
            return self

        def incr(self, key: str) -> MultiRedis.Pipe:
            self.ops.append(("incr", key, None))
            return self

        def execute(self) -> list[object]:
            self.redis.blocks.append([op for op, _, _ in self.ops])
            out: list[object] = []
            for op, key, ex in self.ops:
                if op == "set":
                    created = key not in self.redis.values
                    if created:
                        self.redis.values[key] = 0
                        self.redis.ttls[key] = int(ex or 0)
                    out.append(created or None)
                else:
                    self.redis.values[key] += 1
                    out.append(self.redis.values[key])
            return out


def test_redis_bucket_counts_and_sets_the_window_ttl_in_one_transaction():
    redis = MultiRedis()
    bucket = RedisRateBucket(redis, sleep=lambda s: None)
    bucket.acquire("integrated_report")
    bucket.acquire("integrated_report")
    key = "ratelimit:tiktok_business:integrated_report"
    assert redis.values == {key: 2}
    assert redis.ttls == {key: 60}
    assert redis.blocks == [["set", "incr"], ["set", "incr"]]


def test_integrated_report_chunks_30_days():
    seen: list[tuple[str, str]] = []

    def answer(params: dict[str, str]) -> dict[str, Any]:
        seen.append((params["start_date"], params["end_date"]))
        assert params["report_type"] == "BASIC"
        assert params["data_level"] == "AUCTION_CAMPAIGN"
        assert json.loads(params["dimensions"]) == ["campaign_id", "stat_time_day"]
        assert params["page_size"] == "1000"
        return page([], page_no=1, total_page=1)

    start = dt.date(2026, 1, 1)
    end = start + dt.timedelta(days=89)
    client(FakeHttp(by_query=answer)).integrated_report(ADV, start, end)
    assert seen == [
        ("2026-01-01", "2026-01-30"),
        ("2026-01-31", "2026-03-01"),
        ("2026-03-02", "2026-03-31"),
    ]
    for lo, hi in seen:
        assert (dt.date.fromisoformat(hi) - dt.date.fromisoformat(lo)).days < 30


def test_day_chunks_edges():
    d = dt.date(2026, 5, 1)
    assert day_chunks(d, d) == [(d, d)]
    assert day_chunks(d, d - dt.timedelta(days=1)) == []


def test_gmv_max_report_paging():
    def row(cid: str, day: str) -> dict[str, Any]:
        return {
            "dimensions": {"campaign_id": cid, "stat_time_day": f"{day} 00:00:00"},
            "metrics": {
                "cost": "10.00",
                "gross_revenue": "50.00",
                "orders": "2",
                "roas_bid": "4.0",
            },
        }

    pages = {
        1: page([row("c1", "2026-01-01"), row("c2", "2026-01-01")], page_no=1, total_page=3),
        2: page([row("c1", "2026-01-02")], page_no=2, total_page=3),
        3: page([row("c2", "2026-01-02")], page_no=3, total_page=3),
    }
    seen: list[dict[str, str]] = []

    def answer(params: dict[str, str]) -> dict[str, Any]:
        seen.append(params)
        return pages[int(params["page"])]

    rows = client(FakeHttp(by_query=answer)).gmv_max_report(
        ADV, ["store-1"], dt.date(2026, 1, 1), dt.date(2026, 1, 2), promotion_type="PRODUCT"
    )
    assert len(rows) == 4
    assert [p["page"] for p in seen] == ["1", "2", "3"]
    assert json.loads(seen[0]["store_ids"]) == ["store-1"]
    assert json.loads(seen[0]["filtering"]) == {"gmv_max_promotion_types": ["PRODUCT"]}


def test_gmv_max_spu_report_batches_campaign_ids_by_100():
    seen: list[list[str]] = []

    def answer(params: dict[str, str]) -> dict[str, Any]:
        seen.append(json.loads(params["filtering"])["campaign_ids"])
        assert json.loads(params["dimensions"]) == ["campaign_id", "item_group_id", "stat_time_day"]
        return page([], page_no=1, total_page=1)

    ids = [str(i) for i in range(150)]
    client(FakeHttp(by_query=answer)).gmv_max_spu_report(
        ADV, ["s"], ids, dt.date(2026, 1, 1), dt.date(2026, 1, 7)
    )
    assert [len(b) for b in seen] == [100, 50]


def test_gmv_max_store_ids_keep_only_the_exclusive_advertiser():
    data = ok(
        {
            "store_list": [
                {"store_id": "s1", "exclusive_authorized_advertiser_info": {"advertiser_id": ADV}},
                {
                    "store_id": "s2",
                    "exclusive_authorized_advertiser_info": {"advertiser_id": "other"},
                },
                {"store_id": "s3"},
            ]
        }
    )
    assert client(FakeHttp([data])).gmv_max_store_ids(ADV) == ["s1"]


def test_business_client_transport_failure_is_typed():
    class Boom:
        def get(self, *a: Any, **k: Any) -> Any:
            import requests

            raise requests.ConnectionError("down")

    with pytest.raises(TikTokBusinessAPIError) as excinfo:
        client(Boom()).campaigns(ADV)
    assert excinfo.value.code == 0


def test_business_client_refuses_empty_token():
    with pytest.raises(ValueError) as excinfo:
        TikTokBusinessClient("")
    assert "access_token" in str(excinfo.value)
