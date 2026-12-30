"""ETL-R5 on Postgres: the backfill as juli_app under the shop's scope (RLS on), and Chat's
``open_cards`` SQL answering the same on decision_cards as on the legacy rows.

- legacy cards (proposal + Shopee action card + proposed event) are seeded as the table owner;
- ``jobs.run_shop`` runs as juli_app (the worker role): the scope lets it read and write its
  shop's rows; another shop's legacy cards stay untouched (RLS);
- ``_OPEN_CARDS_LEGACY`` and ``_OPEN_CARDS_DECISIONS`` return the same rows (``card_meta``
  compared as parsed JSON: jsonb renders its text differently), and ``_OPEN_CARDS_MIRRORED``
  flips to true;
- a second shop with several open engine cards on one key migrates whole, unenforced (D714).
Synthetic shops only.
"""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text

from juli_backend.domains.decisions import jobs
from juli_backend.services.analytics_agent import data_service
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

# alembic upgrade in module setup; the 30 s default fails under load
pytestmark = [requires_postgres, pytest.mark.anyio, pytest.mark.timeout(300)]


def _shop(owner_engine) -> uuid.UUID:
    user_id, shop_id = uuid.uuid4(), uuid.uuid4()
    with owner_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO public.users (id, phone) VALUES (:id, NULL)"), {"id": user_id}
        )
        conn.execute(
            text(
                "INSERT INTO public.shops (id, user_id, shop_name, platform, kind) "
                "VALUES (:id, :u, :n, 'shopee', 'real')"
            ),
            {"id": shop_id, "u": user_id, "n": f"r5 synthetic {shop_id.hex[:6]}"},
        )
    return shop_id


def _legacy(owner_engine, shop_id, *, status, item, metric, meta) -> uuid.UUID:
    cid = uuid.uuid4()
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO public.shop_proposals (id, shop_id, platform, cycle, kind, "
                "subject_type, item_id, subject_label, change_before, change_after, reason, "
                "status, revision, code, created_at, updated_at) VALUES (:id, :s, 'shopee', "
                "'2026-12', 'price', 'item', :item, 'synthetic', '{}'::jsonb, "
                "CAST(:after AS jsonb), 'synthetic', :status, 1, :code, now(), now())"
            ),
            {
                "id": cid, "s": shop_id, "item": item, "status": status,
                "after": json.dumps({"change_kind": "price_cut"}), "code": f"JC-{cid.hex[:8]}",
            },
        )  # fmt: skip
        conn.execute(
            text(
                "INSERT INTO public.action_cards (id, shop_id, workflow_key, subject_type, "
                "subject_id, revision, priority, severity, title, description, "
                "recommendation_payload, status, metadata_json) VALUES "
                "(:id, :s, :wk, 'item', :item, 1, 1, 'info', 'Synthetic', '', '{}', "
                "'shopee_reco', :meta)"
            ),
            {
                "id": cid, "s": shop_id, "wk": f"shopee_reco:price_cut:{cid.hex[:12]}",
                "item": item, "meta": json.dumps(meta),
            },
        )  # fmt: skip
        conn.execute(
            text(
                "INSERT INTO public.card_events (id, shop_id, card_id, event_type, actor, "
                "occurred_at, workflow_key, subject_type, subject_id, dedup_key, payload, "
                "source, schema_version, model_version) "
                "VALUES (:e, :s, :id, 'proposed', 'juli', now(), 'shopee_reco:price', 'item', "
                ":item, :dk, CAST(:payload AS jsonb), 'live', 1, 't')"
            ),
            {
                "e": uuid.uuid4(), "s": shop_id, "id": cid, "item": item,
                "dk": f"proposed:{cid}",
                "payload": json.dumps({"id": str(cid), "metric": {"key": metric}}),
            },
        )  # fmt: skip
    return cid


def _query(owner_engine, sql: str, shop_id) -> list[dict]:
    with owner_engine.connect() as conn:
        rows = [dict(r._mapping) for r in conn.execute(text(sql), {"s": shop_id})]
    for r in rows:
        if "card_meta" in r:
            r["card_meta"] = json.loads(r["card_meta"] or "{}")
    return sorted(rows, key=lambda r: r.get("code") or "")


async def test_backfill_as_juli_app_and_chat_open_cards_parity(owner_engine):
    mine, theirs = _shop(owner_engine), _shop(owner_engine)
    for status, item, metric, meta in (
        ("sent", "i1", "gmv", {"source": "shopee_reco"}),
        ("approved", "i2", "aov", {"lifecycle": {"overdue_since": "2026-12-10"}}),
        ("executed", "i3", "ctor", {"reverted": True}),
        ("withdrawn", "i4", "gmv", {"withdrawn": {"reason_code": "expired"}}),
        ("planned", "i1", "aov", {"origin": "manual"}),
    ):
        _legacy(owner_engine, mine, status=status, item=item, metric=metric, meta=meta)
    other = _legacy(owner_engine, theirs, status="sent", item="i1", metric="gmv", meta={})
    before = _query(owner_engine, data_service._OPEN_CARDS_LEGACY, mine)
    assert len(before) == 4  # withdrawn is not open
    assert _query(owner_engine, data_service._OPEN_CARDS_MIRRORED, mine) == [{"mirrored": False}]

    async with juli_app_async_sessionmaker() as factory_:

        @asynccontextmanager
        async def factory():
            async with factory_() as s:
                yield s

        got = await jobs.run_shop(factory, mine)
    assert got.cards == 5
    after = _query(owner_engine, data_service._OPEN_CARDS_DECISIONS, mine)
    assert after == before
    assert _query(owner_engine, data_service._OPEN_CARDS_MIRRORED, mine) == [{"mirrored": True}]
    with owner_engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM public.decision_cards WHERE id = :i"), {"i": other}
            ).scalar_one()
            == 0
        )


async def test_queued_engine_cards_on_one_key_all_migrate_unenforced(owner_engine):
    shop = _shop(owner_engine)
    for status in ("sent", "sent", "approved"):
        _legacy(owner_engine, shop, status=status, item="i1", metric="gmv", meta={})
    async with juli_app_async_sessionmaker() as factory_:

        @asynccontextmanager
        async def factory():
            async with factory_() as s:
                yield s

        got = await jobs.run_shop(factory, shop)
        again = await jobs.run_shop(factory, shop)
    assert (got.cards, got.shared_keys, dict(got.by_status)) == (3, 1, {"sent": 2, "approved": 1})
    # the read switch: set as juli_app under RLS after the matched run; a second run keeps it
    assert (got.switched, again.cards, again.switched) == (True, 0, True)
    with owner_engine.connect() as conn:
        switch = conn.execute(
            text("SELECT cards, by_status FROM public.decision_read_switches WHERE shop_id = :s"),
            {"s": shop},
        ).all()
    assert [tuple(r) for r in switch] == [(3, {"sent": 2, "approved": 1})]
    with owner_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT status, key_enforced FROM public.decision_cards WHERE shop_id = :s "
                "ORDER BY status"
            ),
            {"s": shop},
        ).all()
    assert [tuple(r) for r in rows] == [("approved", False), ("sent", False), ("sent", False)]
