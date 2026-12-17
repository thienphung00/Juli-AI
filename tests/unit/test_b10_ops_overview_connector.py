"""B10-ops-overview-shopee-connected + D10-ops-overview-connector-shops (batch-1217 W1 t2).

Ops Tổng quan judged a shop's connection only from ``tiktok_credentials`` and its last fetch only
from ``tiktok_sync_state``, so a Connector-fed Shopee shop read "Chưa kết nối" with no fetch time.
The header ("cập nhật lúc") was the oldest summary of ALL shops, so one disconnected shop's
month-old summary pinned it, and a Shopee shop's summary was rewritten only on "Làm mới".

- a shop with a live Connector ingest token is connected (``ok``); only revoked / expired tokens
  is ``expired``; no token and no TikTok credential stays ``none``;
- its last fetch is the newest Connector heartbeat (shop aggregate or one computer's);
- the header's time is the oldest summary among CONNECTED shops (all shops only when none is);
- the nightly Shopee walk refreshes each shop's summary (a triggered job, no Làm mới needed), and
  a summary failure never counts as a rebuild failure.

SQLite, synthetic shops only.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta

from juli_backend.models.ingest import IngestToken
from juli_backend.models.ops import OpsShopDailySummary
from juli_backend.models.shopee_connector import ShopeeConnectorState, ShopeeConnectorTokenState
from juli_backend.services.ops import overview
from juli_backend.services.shopee_analytics import nightly
from tests.support.builders import make_shop, make_user

NOW = datetime(2026, 12, 17, 6, 0)  # naive UTC, as stored
#: what callers pass (``overview._naive_utc`` reads a naive value as local time)
AT = NOW.replace(tzinfo=UTC)


async def _shopee_shop(session):
    owner = await make_user(session, email=f"seller-{uuid.uuid4().hex[:6]}@example.com")
    return await make_shop(
        session, owner, shop_name="Synthetic Shopee shop", platform="shopee", tiktok_shop_id=None
    )


async def _token(session, shop_id, *, revoked: bool = False, expired: bool = False) -> uuid.UUID:
    token_id = uuid.uuid4()
    created = NOW - timedelta(days=100 if expired else 5)
    session.add(
        IngestToken(
            id=token_id,
            shop_id=shop_id,
            token_hash=uuid.uuid4().hex * 2,
            platform="shopee",
            created_at=created,
            expires_at=created + timedelta(days=90),
            revoked_at=NOW - timedelta(days=1) if revoked else None,
        )
    )
    await session.flush()
    return token_id


async def _row(session, shop_id) -> dict:
    await overview.refresh_shop_summary(session, shop_id, now=AT)
    await session.flush()
    data = await overview.build_overview(session, now=AT)
    return {r["shop_id"]: r for r in data["shops"]}[str(shop_id)]


async def test_a_connector_fed_shopee_shop_is_connected_with_its_heartbeat(session):
    shop = await _shopee_shop(session)
    await _token(session, shop.id)
    beat = NOW - timedelta(hours=2)
    session.add(ShopeeConnectorState(shop_id=shop.id, heartbeat_at=beat))
    await session.flush()
    row = await _row(session, shop.id)
    assert row["connection"] == overview.CONN_OK
    assert row["last_poll_at"] == beat.isoformat()
    assert row["active"] is True


async def test_the_newest_computer_heartbeat_is_the_last_fetch(session):
    shop = await _shopee_shop(session)
    token_id = await _token(session, shop.id)
    newer = NOW - timedelta(minutes=30)
    session.add(ShopeeConnectorState(shop_id=shop.id, heartbeat_at=NOW - timedelta(hours=5)))
    session.add(ShopeeConnectorTokenState(token_id=token_id, shop_id=shop.id, heartbeat_at=newer))
    await session.flush()
    row = await _row(session, shop.id)
    assert row["connection"] == overview.CONN_OK and row["last_poll_at"] == newer.isoformat()


async def test_a_connected_shop_with_a_silent_connector_is_not_active(session):
    shop = await _shopee_shop(session)
    await _token(session, shop.id)
    session.add(ShopeeConnectorState(shop_id=shop.id, heartbeat_at=NOW - timedelta(days=3)))
    await session.flush()
    row = await _row(session, shop.id)
    assert row["connection"] == overview.CONN_OK and row["active"] is False


async def test_only_revoked_or_expired_tokens_is_expired(session):
    revoked = await _shopee_shop(session)
    await _token(session, revoked.id, revoked=True)
    expired = await _shopee_shop(session)
    await _token(session, expired.id, expired=True)
    assert (await _row(session, revoked.id))["connection"] == overview.CONN_EXPIRED
    assert (await _row(session, expired.id))["connection"] == overview.CONN_EXPIRED


async def test_no_token_and_no_credential_stays_not_connected(session):
    shop = await _shopee_shop(session)
    row = await _row(session, shop.id)
    assert row["connection"] == overview.CONN_NONE and row["last_poll_at"] is None


async def test_a_disconnected_shops_old_summary_does_not_set_the_header(session):
    connected = await _shopee_shop(session)
    await _token(session, connected.id)
    session.add(ShopeeConnectorState(shop_id=connected.id, heartbeat_at=NOW - timedelta(hours=1)))
    gone = await _shopee_shop(session)
    session.add(
        OpsShopDailySummary(
            shop_id=gone.id,
            payload={"connection": overview.CONN_NONE},
            data_through=date(2026, 11, 5),
            generated_at=NOW - timedelta(days=41),
        )
    )
    await session.flush()
    await overview.refresh_shop_summary(session, connected.id, now=AT)
    await session.flush()
    data = await overview.build_overview(session, now=AT)
    assert data["generated_at"] == NOW.isoformat()


async def test_the_header_falls_back_to_all_shops_when_none_is_connected(session):
    gone = await _shopee_shop(session)
    old = NOW - timedelta(days=41)
    session.add(
        OpsShopDailySummary(
            shop_id=gone.id, payload={"connection": overview.CONN_NONE}, generated_at=old
        )
    )
    await session.flush()
    data = await overview.build_overview(session, now=AT)
    assert data["generated_at"] == old.isoformat()


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


async def test_the_nightly_walk_refreshes_each_shops_ops_summary(caplog):
    shops = [uuid.UUID(int=1), uuid.UUID(int=2)]
    refreshed: list[uuid.UUID] = []

    async def enumerate_fn(_session):
        return list(shops)

    async def rebuild_fn(_session, shop_id, *, today, days):
        if shop_id == shops[0]:
            raise ValueError("synthetic")
        return 2

    async def summary_fn(_session, shop_id):
        refreshed.append(shop_id)
        if shop_id == shops[1]:
            raise RuntimeError("synthetic")

    with caplog.at_level(logging.ERROR, logger=nightly.__name__):
        report = await nightly.run_shopee_rebuild(
            lambda: _Session(), today=date(2026, 12, 17), enumerate_fn=enumerate_fn,
            rebuild_fn=rebuild_fn, scope=None, summary_fn=summary_fn,
        )  # fmt: skip
    # a failed rebuild still refreshes the Ops row; a failed refresh is not a rebuild failure
    assert refreshed == shops and report.failed == 1 and report.days == 2
    (line,) = [r for r in caplog.records if r.message.startswith("shopee_ops_summary_failed")]
    assert "type=RuntimeError" in line.message and "synthetic" not in line.message


async def test_the_nightly_task_passes_the_ops_summary_refresh(monkeypatch):
    from juli_backend.workers.tasks import shopee_layer4_rebuild as task

    seen: dict[str, object] = {}

    async def fake_run(factory, *, today, summary_fn=None, **_kw):
        seen["summary_fn"] = summary_fn
        return nightly.NightlyReport(0, 0, 0, 0)

    async def no_roles(_factory):
        return {}

    monkeypatch.setattr(nightly, "run_shopee_rebuild", fake_run)
    monkeypatch.setattr(task, "_assign_keyword_roles", no_roles)
    await task._run(lambda: _Session())
    assert seen["summary_fn"] is overview.refresh_shop_summary


async def test_an_expired_shops_old_summary_does_not_set_the_header(session):
    """The header's time is over ``ok`` shops only, as ``_data_through`` is: an expired shop's
    stale summary (never refreshed) must not pin it either (verifier finding, t2)."""
    connected = await _shopee_shop(session)
    await _token(session, connected.id)
    session.add(ShopeeConnectorState(shop_id=connected.id, heartbeat_at=NOW - timedelta(hours=1)))
    expired = await _shopee_shop(session)
    session.add(
        OpsShopDailySummary(
            shop_id=expired.id,
            payload={"connection": overview.CONN_EXPIRED},
            data_through=date(2026, 11, 5),
            generated_at=NOW - timedelta(days=41),
        )
    )
    await session.flush()
    await overview.refresh_shop_summary(session, connected.id, now=AT)
    await session.flush()
    data = await overview.build_overview(session, now=AT)
    assert data["generated_at"] == NOW.isoformat()
