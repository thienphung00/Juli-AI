"""C1 (owner #112, #124): a card Chat creates goes through the daily job's own path for EVERY kind.

On the bank's seeded shop (SQLite, invented figures), for each kind of `kinds.KINDS` and each
target (the shop, every product), Chat's `ServiceCardEngine.engine_card` is compared with the
daily job's build of the same change, written here the way `service.generate_cards` builds it:
the daily generation's candidate of that kind (`build_candidates`), else the kind's generator
(`GENERATORS`), then `build_card` + `build_versions` + the engine result per version
(`result_store.compute_many`). Same spec, same stored result; the card's kind is the kind asked for
and its title comes from the kind's own rule. A kind with no spec builder makes no card.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from juli_backend.services.analytics_agent.cards_service import ServiceCardEngine
from juli_backend.services.shopee_recommendations.kinds import KINDS, VOUCHER_KINDS
from tests.unit.analytics_agent.bank.world import build_sqlite, sqlite_factory

# The module fixture builds every (kind, target) card twice: about 25 s alone, more under a loaded
# worker (-n 4). The 30 s default covers fixture setup, so the first test errored on a busy box
# (CL-flake-chat-cards-daily-path); the budget is the fixture's real cost, not a retry.
pytestmark = pytest.mark.timeout(180)

AS_OF = date(2026, 10, 7)  # the seeded shop's last complete day (bank DEFAULT_AS_OF)
NOW = datetime(AS_OF.year, AS_OF.month, AS_OF.day, 12)
TARGETS: tuple[str | None, ...] = (None, "1001", "1002", "1003")
SPEC_KEYS = ("change_kind", "title", "inputs", "scope", "wiring_key", "candidate_extra")


def _about(env: Any, c: Any, item: str | None) -> bool:
    from juli_backend.services.shopee_recommendations.generators import _campaign_of

    if item is None:
        return True
    if item in c.items or item in {str(c.extra.get(k)) for k in ("addon_item", "gift_item")}:
        return True
    return (
        KINDS[c.kind].subject_type == "campaign"
        and c.campaign_key is not None
        and c.campaign_key == _campaign_of(env, item)
    )


async def _daily(
    factory: Any, shop_id: Any, env: Any, cands: list[Any], kind: str, item: str | None
) -> dict[str, Any] | None:
    """The daily job's card of (kind, item), built inline as `generate_cards` builds a card, on
    the daily job's env and candidates (`load_env` + `build_candidates`, loaded once)."""
    from juli_backend.services.shopee_recommendations import kol_cards, result_store, versions
    from juli_backend.services.shopee_recommendations.cards import build_card
    from juli_backend.services.shopee_recommendations.generators import GENERATORS
    from juli_backend.services.shopee_recommendations.service import apply_acceptance_defaults

    async with factory() as s:
        try:
            mine = [c for c in cands if c.kind == kind and _about(env, c, item)]
            if not mine and kind in ("affiliate_sample", "affiliate_invite"):
                mine = [c for c in kol_cards.generate(env) if c.kind == kind]
                mine = [c for c in mine if _about(env, c, item)]
            elif not mine and kind in GENERATORS:
                gen, needs_item = GENERATORS[kind]
                if needs_item and not item:
                    return None
                try:
                    out = gen(env, None, item or "")
                except Exception:
                    return None
                mine = [c for c in out if c.kind == kind and _about(env, c, item)]
            if not mine:
                return None
            for c in mine:
                apply_acceptance_defaults(env, c)
            card = build_card(env, mine[0], now=NOW)
            if card is None:
                return None
            card["versions"] = versions.build_versions(env, mine[0], card, now=NOW)
            [blocks] = await result_store.compute_many(
                s, shop_id, env, [result_store.Job(card)], now=NOW
            )
            result_store.write_into(card, blocks)
            result_store.rank_from_results(card)
            return card
        finally:
            await s.rollback()


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory: pytest.TempPathFactory) -> dict[tuple[str, str | None], Any]:
    path: Path = tmp_path_factory.mktemp("chat_cards") / "shop.sqlite"
    shop_id = build_sqlite(path)

    async def go() -> dict[tuple[str, str | None], Any]:
        out: dict[tuple[str, str | None], Any] = {}
        from juli_backend.services.shopee_recommendations.loader import load_env
        from juli_backend.services.shopee_recommendations.service import build_candidates

        async with sqlite_factory(path) as factory:
            async with factory() as s:
                env = await load_env(s, shop_id, as_of=AS_OF, now=NOW)
                cands, _ = await build_candidates(s, shop_id, env)
                await s.rollback()
            engine = ServiceCardEngine(factory, shop_id)  # one per Chat run, as in production
            for kind in KINDS:
                for item in TARGETS:
                    chat = await engine.engine_card(kind, item, AS_OF)
                    daily = await _daily(factory, shop_id, env, cands, kind, item)
                    out[(kind, item)] = (chat, daily)
        return out

    return asyncio.run(go())


def _spec(card: dict[str, Any]) -> dict[str, Any]:
    import json

    keep = {k: card.get(k) for k in SPEC_KEYS}
    keep["versions"] = [
        {"label": v.get("label"), "inputs": v.get("inputs"), "result": v.get("result")}
        for v in card.get("versions") or []
    ]
    return json.loads(json.dumps(keep, default=str, ensure_ascii=False))


def _title_head(kind: str, card: dict[str, Any]) -> str:
    from juli_backend.services.shopee_recommendations.kinds import voucher_title

    if kind in VOUCHER_KINDS:
        scope = "product" if (card.get("scope") or {}).get("product_ids") else "shop"
        return voucher_title(kind, scope, (card.get("inputs") or {}).get("min_spend"))
    return KINDS[kind].label


@pytest.mark.parametrize("kind", list(KINDS))
def test_chat_card_is_the_daily_card_for_every_kind(
    kind: str, outcomes: dict[tuple[str, str | None], Any]
) -> None:
    from juli_backend.services.shopee_recommendations.generators import has_spec_builder

    for item in TARGETS:
        chat, daily = outcomes[(kind, item)]
        where = f"{kind} / {item}"
        if daily is None:
            assert not chat["ok"], f"{where}: Chat made a card the daily job does not: {chat}"
            if not has_spec_builder(kind):
                assert chat["reason"] == "no_generator_for_kind", where
            continue
        assert chat["ok"], f"{where}: the daily job builds this card, Chat did not: {chat}"
        card = chat["card"]
        assert card["change_kind"] == kind, f"{where}: a card of another kind"
        assert str(card["title"]).startswith(_title_head(kind, card)), f"{where}: {card['title']}"
        assert _spec(card) == _spec(daily), f"{where}: Chat's spec / result differs from daily"


def test_every_kind_was_compared_and_some_built(
    outcomes: dict[tuple[str, str | None], Any],
) -> None:
    """The comparison is not vacuous: the seeded shop yields cards for several kinds, and the
    ads kinds of one generator never swap (the remove-product fault)."""
    built = {k for (k, _), (chat, _d) in outcomes.items() if chat["ok"]}
    assert len(built) >= 5, built
    for (kind, item), (chat, _d) in outcomes.items():
        if chat["ok"]:
            assert chat["card"]["change_kind"] == kind, (kind, item)


def test_the_daily_job_and_chat_call_the_same_functions() -> None:
    """One path: `generate_cards` and `ServiceCardEngine.engine_card` both build through
    `service.build_one` and price through `service.store_results`; Chat picks its candidate with
    `generators.candidates_for` (never the first candidate of a many-kind generator)."""
    import inspect

    from juli_backend.services.shopee_recommendations import service

    daily = inspect.getsource(service.generate_cards)
    chat = inspect.getsource(ServiceCardEngine.engine_card)
    for fn in ("build_one(", "store_results("):
        assert fn in daily and fn in chat, fn
    assert "candidates_for(" in chat and "build_card(" not in chat
