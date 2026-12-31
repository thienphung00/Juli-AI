"""ETL-B5 t3 on Postgres: card sync's real path, as juli_app under the shop's scope.

The job (``jobs/card_sync.run_shop``) reads the stored ``bottleneck_signals`` rows of the end day
and the one before, and the domain writes ``decision_cards`` through ``create_bottleneck_card``:
create -> update in place -> resolved after two clear days, each run its own transaction, on
the open-key index ``uq_decision_cards_open_engine_key`` (one open key-enforced card per key: a
second open one is refused while the first is open, and allowed once it is resolved).
Synthetic shop and figures only.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from juli_backend.database.tenant_context import with_shop_scope
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres, pytest.mark.timeout(300)]

D0 = date(2026, 12, 20)
NOW = datetime(2026, 12, 21, 3, 0, 0)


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
            {"id": shop_id, "u": user_id, "n": f"b5 synthetic {shop_id.hex[:6]}"},
        )
        conn.execute(
            text(
                "INSERT INTO public.decision_read_switches "
                "(shop_id, switched_at, cards, by_status) "
                "VALUES (:s, :at, 0, '{}'::jsonb)"
            ),
            {"s": shop_id, "at": NOW},
        )
    return shop_id


def _rows(gmv: str | None) -> list[dict]:
    marker = {
        "platform": "shopee", "level": "shop", "item_id": "", "metric": "__judged__",
        "status": "judged", "engine_version": "test", "stale": False,
    }  # fmt: skip
    if gmv is None:
        return [marker]
    signal = {
        "platform": "shopee", "level": "product", "item_id": "item-1", "metric": "ctor",
        "status": "signal", "rank": 1, "kind": "funnel", "path": "a",
        "current": Decimal("0.05"), "reference": Decimal("0.1"), "bound": Decimal("0.08"),
        "sigma": Decimal("0.01"), "drop_pct": 50.0, "delta_gmv": Decimal(gmv),
        "delta_profit": None, "share_of_period_gmv": 0.05, "strategies": [],
        "hidden_strategies": [], "notes": [], "engine_version": "test", "stale": False,
    }  # fmt: skip
    return [signal, marker]


async def _run(factory, shop_id, n: int, gmv: str | None, *, switched: bool = True) -> dict:
    from juli_backend.jobs import card_sync
    from juli_backend.repositories.bottleneck_signals import BottleneckSignalsRepo

    end = D0 + timedelta(n)
    async with factory() as session, with_shop_scope(session, shop_id):
        await BottleneckSignalsRepo(session).replace(shop_id, 7, end, _rows(gmv))
        result = await card_sync.run_shop(
            session,
            shop_id,
            "shopee",
            written={"7": {"end_day": end.isoformat()}},
            now=NOW + timedelta(n),
            switched=switched,
        )
        await session.commit()
    return result.as_json()


async def _cards(factory, shop_id):
    from juli_backend.models.decision_cards import DecisionCard

    async with factory() as session, with_shop_scope(session, shop_id):
        return list(
            (
                await session.scalars(
                    select(DecisionCard)
                    .where(DecisionCard.shop_id == shop_id)
                    .order_by(DecisionCard.created_at)
                )
            ).all()
        )


async def _second_open_card(factory, shop_id) -> None:
    """A second key-enforced engine card on the same key, through the one entry point."""
    from juli_backend.domains.decisions import facade as decisions

    async with factory() as session, with_shop_scope(session, shop_id):
        await decisions.create_bottleneck_card(
            session,
            decisions.NewCard(
                id=uuid.uuid4(),
                shop_id=shop_id,
                cycle="bottleneck",
                kind="bottleneck",
                subject_type="item",
                item_id="item-1",
                subject_label="Synthetic product",
                change_after={},
                reason="synthetic",
                metric="ctor",
                origin=None,
                now=NOW,
            ),
        )
        await session.commit()


async def test_create_update_resolve_on_the_open_key_index_as_juli_app(owner_engine):
    shop_id = _shop(owner_engine)
    async with juli_app_async_sessionmaker() as factory:
        assert (await _run(factory, shop_id, 0, "1000000"))["created"] == 1
        (card,) = await _cards(factory, shop_id)
        assert (card.status, card.platform, card.metric, card.closed_at) == (
            "sent",
            "shopee",
            "ctor",
            None,
        )
        with pytest.raises(IntegrityError) as excinfo:
            await _second_open_card(factory, shop_id)
        assert "uq_decision_cards_open_engine_key" in str(excinfo.value)

        assert (await _run(factory, shop_id, 1, "1500000"))["updated"] == 1
        (card,) = await _cards(factory, shop_id)
        assert card.meta["engine"]["figures"]["delta_gmv"] == "1500000.00"
        assert card.meta["engine"]["worse"] is True

        assert (await _run(factory, shop_id, 2, None))["resolved"] == 0
        assert (await _run(factory, shop_id, 3, None))["resolved"] == 1
        (card,) = await _cards(factory, shop_id)
        assert (card.status, card.withdrawn_reason) == ("withdrawn", "resolved")

        await _second_open_card(factory, shop_id)  # the key is free again
        assert len(await _cards(factory, shop_id)) == 2


async def test_f2_chat_open_cards_never_reads_a_shadow_card(owner_engine):
    """D853 (4) / verify F2: Chat's ``open_cards`` on ``decision_cards`` (``_OPEN_CARDS_DECISIONS``:
    the advisor's ``open_cards`` tool, the draft dedup in ``cards.py`` / ``create_card.py``, the
    weekly brief and the engine's "open cards" answer all read it) leaves a hidden engine card out;
    a visible one (a switched-on shop) is read as before."""
    from juli_backend.services.analytics_agent import data_service

    def chat(shop_id) -> list:
        with owner_engine.connect() as conn:
            rows = conn.execute(text(data_service._OPEN_CARDS_DECISIONS), {"s": shop_id})
            return [dict(r._mapping)["kind"] for r in rows]

    hidden, shown = _shop(owner_engine), _shop(owner_engine)
    async with juli_app_async_sessionmaker() as factory:
        assert (await _run(factory, hidden, 0, "1000000", switched=False))["shadow"] == 1
        assert (await _run(factory, shown, 0, "1000000", switched=True))["shadow"] == 0
    with owner_engine.connect() as conn:
        n = conn.execute(
            text("SELECT count(*) FROM public.decision_cards WHERE shop_id = :s"), {"s": hidden}
        ).scalar_one()
    assert n == 1  # the hidden card exists
    assert chat(hidden) == []
    assert chat(shown) == ["bottleneck"]
