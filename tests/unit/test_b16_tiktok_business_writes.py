"""B16.T1: the guarded TikTok API for Business write client.

No network: a fake ``http`` records every POST. Ids and figures are synthetic. Every refusal test
asserts the fake received no call at all.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from juli_backend.integrations.tiktok.business import (
    ENDPOINTS,
    SANDBOX_BASE_URL,
    WRITE_ENDPOINTS,
    TikTokBusinessAPIError,
    TikTokBusinessClient,
    TikTokBusinessThrottledError,
    TikTokBusinessTokenInvalidError,
    TikTokBusinessWriteRefusedError,
    WriteAuthorization,
)

TOKEN = "synthetic-advertiser-token-abcdef"
ADV = "7000000000000000001"
CAMPAIGN = "1800000000000000001"
AUTH = WriteAuthorization(authorization_id="auth-synthetic-1")
MARKER = {"capability": "production_write", "authorization_id": "auth-synthetic-1"}


class FakeResponse:
    def __init__(self, body: Any) -> None:
        self._body = body

    def json(self) -> Any:
        return self._body


class FakeHttp:
    """Records each POST (and any GET, which a write must never make)."""

    def __init__(self, answers: list[Any] | None = None) -> None:
        self.answers = list(answers or [])
        self.posts: list[dict[str, Any]] = []
        self.gets: list[dict[str, Any]] = []

    def post(
        self, url: str, *, json: dict[str, Any], headers: dict[str, str], timeout: float
    ) -> FakeResponse:
        self.posts.append({"url": url, "json": json, "headers": headers})
        return FakeResponse(self.answers.pop(0))

    def get(self, *args: Any, **kwargs: Any) -> FakeResponse:  # pragma: no cover
        self.gets.append({"args": args, "kwargs": kwargs})
        raise AssertionError("a write must not GET")


def ok(data: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"code": 0, "message": "OK", "request_id": "req-w-ok", "data": data or {}}


def err(code: int, message: str) -> dict[str, Any]:
    return {"code": code, "message": message, "request_id": "req-w-err", "data": {}}


def make(http: FakeHttp, base_url: str | None = None, sleeps: list[float] | None = None):
    record = sleeps if sleeps is not None else []
    return TikTokBusinessClient(TOKEN, http=http, base_url=base_url, sleep=record.append)


def sandbox_client(http: FakeHttp) -> TikTokBusinessClient:
    return make(http, base_url=SANDBOX_BASE_URL)


# -- item 1: the map ---------------------------------------------------------


def test_write_map_is_post_and_separate_from_the_read_map():
    assert set(WRITE_ENDPOINTS) == {
        "gmv_max_campaign_update",
        "campaign_status_update",
        "campaign_update",
        "adgroup_budget_update",
    }
    assert {m for m, _ in WRITE_ENDPOINTS.values()} == {"POST"}
    assert not set(WRITE_ENDPOINTS) & set(ENDPOINTS)
    assert {m for m, _ in ENDPOINTS.values()} == {"GET"}


# -- item 4: the exclusions --------------------------------------------------


def test_write_map_never_holds_the_excluded_paths():
    paths = [p for _, p in WRITE_ENDPOINTS.values()]
    assert "/gmv_max/exclusive_authorization/create/" not in paths
    assert "/campaign/gmv_max/create/" not in paths
    for path in paths:
        assert "/delete/" not in path, path
        assert not path.startswith(("/bc/", "/file/", "/creative/")), path
        assert "/creative/" not in path, path
        assert "exclusive_authorization" not in path, path


def test_status_write_refuses_delete_before_any_http():
    http = FakeHttp()
    with pytest.raises(ValueError):
        sandbox_client(http).campaign_status(ADV, [CAMPAIGN], "DELETE")
    assert http.posts == []


# -- item 3: the guard -------------------------------------------------------


def _write_calls(c: TikTokBusinessClient, **kw: Any):
    return [
        lambda: c.gmv_max_update(ADV, CAMPAIGN, budget=100, **kw),
        lambda: c.campaign_status(ADV, [CAMPAIGN], "DISABLE", **kw),
        lambda: c.campaign_update(ADV, CAMPAIGN, budget=100, **kw),
        lambda: c.adgroup_budget_update(ADV, [{"adgroup_id": "g1", "budget": 100}], **kw),
    ]


@pytest.mark.parametrize(
    "base_url",
    [
        None,  # production host
        "https://business-api.tiktok.com",
        "https://sandbox-ads.tiktok.com.evil.example",  # look-alike
        "https://sandbox-ads.tiktok.com:8443",
        "http://sandbox-ads.tiktok.com",
        "https://sandbox-ads.tiktok.com/extra",
        "https://sandbox-ads.tiktok.com/",  # trailing slash: not the pinned value (verify F1)
        "https://other.example.test",  # an env-overridden host
    ],
)
def test_every_write_refuses_without_capability_on_a_non_sandbox_host(base_url):
    http = FakeHttp()
    for call in _write_calls(make(http, base_url=base_url)):
        with pytest.raises(TikTokBusinessWriteRefusedError):
            call()
    assert http.posts == [] and http.gets == []


def test_env_overridden_host_does_not_count_as_sandbox(monkeypatch):
    monkeypatch.setenv(
        "TIKTOK_BUSINESS_API_BASE_URL", "https://sandbox-ads.tiktok.com.evil.example"
    )
    http = FakeHttp()
    with pytest.raises(TikTokBusinessWriteRefusedError):
        make(http, base_url="https://sandbox-ads.tiktok.com.evil.example").campaign_update(
            ADV, CAMPAIGN, budget=10
        )
    assert http.posts == []


def test_sandbox_host_writes_without_capability():
    http = FakeHttp([ok()])
    sandbox_client(http).campaign_update(ADV, CAMPAIGN, budget=10)
    assert len(http.posts) == 1
    assert http.posts[0]["url"] == SANDBOX_BASE_URL + "/open_api/v1.3/campaign/update/"


def test_production_host_writes_with_the_capability():
    http = FakeHttp([ok()])
    make(http).campaign_update(ADV, CAMPAIGN, budget=10, authorization=AUTH)
    assert http.posts[0]["url"] == "https://business-api.tiktok.com/open_api/v1.3/campaign/update/"


def test_authorization_is_built_only_from_the_granted_marker():
    assert WriteAuthorization.from_marker(MARKER) == AUTH
    bad_markers: list[Any] = [
        None,
        {},
        {"capability": "read_only", "authorization_id": "x"},
        {"capability": "production_write"},
        {"capability": "production_write", "authorization_id": ""},
        "production_write",
    ]
    for bad in bad_markers:
        with pytest.raises(TikTokBusinessWriteRefusedError):
            WriteAuthorization.from_marker(bad)
    with pytest.raises(TikTokBusinessWriteRefusedError):
        WriteAuthorization(authorization_id="")


def test_a_non_authorization_object_is_refused_before_http():
    http = FakeHttp()
    not_an_authorization: Any = MARKER
    with pytest.raises(TikTokBusinessWriteRefusedError):
        make(http).campaign_update(ADV, CAMPAIGN, budget=10, authorization=not_an_authorization)
    assert http.posts == []


# -- item 2: the methods -----------------------------------------------------


def test_gmv_max_update_body_and_headers():
    http = FakeHttp([ok({"campaign_id": CAMPAIGN})])
    out = sandbox_client(http).gmv_max_update(ADV, CAMPAIGN, budget=250, roas_bid=3.5)
    assert out == {"campaign_id": CAMPAIGN}
    call = http.posts[0]
    assert call["url"].endswith("/open_api/v1.3/campaign/gmv_max/update/")
    assert call["json"] == {
        "advertiser_id": ADV,
        "campaign_id": CAMPAIGN,
        "budget": 250,
        "roas_bid": 3.5,
    }
    assert call["headers"]["Access-Token"] == TOKEN


def test_gmv_max_update_omits_unset_fields_and_needs_one():
    http = FakeHttp([ok()])
    sandbox_client(http).gmv_max_update(ADV, CAMPAIGN, roas_bid=2.0)
    assert http.posts[0]["json"] == {
        "advertiser_id": ADV,
        "campaign_id": CAMPAIGN,
        "roas_bid": 2.0,
    }
    with pytest.raises(ValueError):
        sandbox_client(FakeHttp()).gmv_max_update(ADV, CAMPAIGN)


def test_campaign_status_enable_and_disable_only():
    http = FakeHttp([ok(), ok()])
    c = sandbox_client(http)
    c.campaign_status(ADV, [CAMPAIGN], "ENABLE")
    c.campaign_status(ADV, [CAMPAIGN], "DISABLE")
    assert [p["json"]["operation_status"] for p in http.posts] == ["ENABLE", "DISABLE"]
    assert http.posts[0]["json"]["campaign_ids"] == [CAMPAIGN]
    assert http.posts[0]["url"].endswith("/campaign/status/update/")
    for bad_ids in ([], [str(i) for i in range(21)]):
        with pytest.raises(ValueError):
            c.campaign_status(ADV, bad_ids, "ENABLE")
    assert len(http.posts) == 2


def test_campaign_update_and_adgroup_budget_bodies():
    http = FakeHttp([ok(), ok()])
    c = sandbox_client(http)
    c.campaign_update(ADV, CAMPAIGN, budget=90)
    rows = [{"adgroup_id": "g1", "budget": 40}]
    c.adgroup_budget_update(ADV, rows)
    assert http.posts[0]["json"] == {"advertiser_id": ADV, "campaign_id": CAMPAIGN, "budget": 90}
    assert http.posts[0]["url"].endswith("/campaign/update/")
    assert http.posts[1]["json"] == {"advertiser_id": ADV, "budget": rows}
    assert http.posts[1]["url"].endswith("/adgroup/budget/update/")
    with pytest.raises(ValueError):
        c.adgroup_budget_update(ADV, [])
    with pytest.raises(ValueError):
        c.adgroup_budget_update(ADV, [{"adgroup_id": "g", "budget": 1}] * 21)
    assert len(http.posts) == 2


def test_errors_map_like_reads():
    http = FakeHttp([err(40002, "bad field"), err(40105, "Access token is invalid")])
    c = sandbox_client(http)
    with pytest.raises(TikTokBusinessAPIError) as e1:
        c.campaign_update(ADV, CAMPAIGN, budget=1)
    assert (e1.value.code, e1.value.request_id) == (40002, "req-w-err")
    with pytest.raises(TikTokBusinessTokenInvalidError):
        c.campaign_update(ADV, CAMPAIGN, budget=1)


def test_throttle_is_raised_and_never_resent():
    sleeps: list[float] = []
    http = FakeHttp([err(40100, "too many requests"), ok()])
    c = make(http, base_url=SANDBOX_BASE_URL, sleeps=sleeps)
    with pytest.raises(TikTokBusinessThrottledError):
        c.campaign_update(ADV, CAMPAIGN, budget=1)
    assert len(http.posts) == 1 and sleeps == []


def test_transport_error_is_raised_and_never_resent():
    import requests

    class Boom(FakeHttp):
        def post(self, *a: Any, **k: Any) -> FakeResponse:
            self.posts.append({})
            raise requests.ConnectionError("down")

    http = Boom()
    with pytest.raises(TikTokBusinessAPIError) as e:
        sandbox_client(http).campaign_update(ADV, CAMPAIGN, budget=1)
    assert e.value.code == 0 and len(http.posts) == 1


#: Attributes every LogRecord carries (timestamps, pid, thread...), never the client's own fields;
#: their values (``created``, ``relativeCreated``) can contain any short number by chance.
_STANDARD_RECORD_KEYS = frozenset(
    logging.LogRecord("n", logging.INFO, "p", 1, "m", None, None).__dict__
)
#: Body values distinctive enough that no timestamp or id can contain them by chance.
_BUDGET_SENTINEL = 73918265
_ROAS_SENTINEL = 6.48137


def _logged_text(record: logging.LogRecord) -> str:
    """The message and the fields the client added (``extra``), nothing LogRecord adds itself."""
    extra = {k: v for k, v in record.__dict__.items() if k not in _STANDARD_RECORD_KEYS}
    return f"{record.getMessage()} {extra}"


def test_write_logs_path_code_request_id_never_the_body_or_token(caplog):
    http = FakeHttp([ok()])
    with caplog.at_level(logging.INFO):
        sandbox_client(http).gmv_max_update(
            ADV, CAMPAIGN, budget=_BUDGET_SENTINEL, roas_bid=_ROAS_SENTINEL
        )
    records = [r for r in caplog.records if r.name.endswith("business.client")]
    assert records
    text = " ".join(_logged_text(r) for r in records)
    assert "req-w-ok" in text and "/campaign/gmv_max/update/" in text
    for secret in (TOKEN, ADV, str(_BUDGET_SENTINEL), str(_ROAS_SENTINEL)):
        assert secret not in text


def test_the_log_check_ignores_record_timestamps():
    """GAP-flaky-b16-log-substring: ``relativeCreated`` once contained "4.2" and failed a gate.
    A record whose timestamps contain a body value must not count as logging it."""
    record = logging.LogRecord("x.business.client", logging.INFO, "p", 1, "write ok", None, None)
    record.created = float(f"1767000000.{_BUDGET_SENTINEL}")
    record.relativeCreated = _ROAS_SENTINEL
    record.request_id = "req-w-ok"
    text = _logged_text(record)
    assert "req-w-ok" in text
    assert str(_BUDGET_SENTINEL) not in text and str(_ROAS_SENTINEL) not in text
    # positive control: the same value in a field the client added is still caught
    record.budget = _BUDGET_SENTINEL
    assert str(_BUDGET_SENTINEL) in _logged_text(record)
