"""R1.F5 (D469 C1): ONE anchor in ``juli_backend.facts.anchor``. Synthetic data, SQLite.

The four fallback copies (``queries.default_anchor``, ``queries.resolve_window``'s own
fallback, ``service.anchor_for`` and ``funnel.anchor_window``) read the one entry; the old
paths are the same objects.
"""

from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from juli_backend.facts import anchor as facts_anchor
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.services.shopee_analytics import funnel, loaders, queries, stored, windows
from tests.support.builders import make_shop, make_user
from tests.support.shopee_analytics import CUR_END, _daily, seed_shopee_shop

REPO = Path(__file__).resolve().parents[2]


async def test_anchor_prefers_last_complete_day(session):
    """A materialized day that is complete and differs from the last ``shop_overview`` day wins
    and the payload says which table limited it."""
    seeded = await seed_shopee_shop(session, materialized=False)
    session.add(
        ShopeeShopMetricsDaily(
            shop_id=seeded.shop_id,
            day=CUR_END - timedelta(days=1),
            order_type="confirmed",
            complete=True,
        )
    )
    await session.flush()
    anchor = await facts_anchor.load_anchor(session, seeded.shop_id)
    assert anchor is not None
    assert anchor.day == CUR_END - timedelta(days=1)
    assert anchor.limited_by == "shopee_shop_metrics_daily"
    assert await facts_anchor.default_as_of(session, seeded.shop_id) == anchor.day
    assert await facts_anchor.anchor_day(session, seeded.shop_id) == anchor.day


async def test_anchor_falls_back_without_shop_overview(session):
    seeded = await seed_shopee_shop(session, materialized=False)
    for row in (
        await session.execute(
            select(PlatformDailyMetric).where(
                PlatformDailyMetric.shop_id == seeded.shop_id,
                PlatformDailyMetric.dataset == "shop_overview",
            )
        )
    ).scalars():
        await session.delete(row)
    await session.flush()
    anchor = await facts_anchor.load_anchor(session, seeded.shop_id)
    assert anchor is not None and anchor.day == CUR_END and anchor.source == "auto"


async def test_anchor_tiktok_only_shop(session):
    """A shop with no raw anchor (a TikTok shop) anchors on its newest complete layer-4 day, in
    every window path."""
    user = await make_user(session)
    shop = await make_shop(session, user, platform="tiktok", shop_name="Synthetic TikTok Shop")
    day = CUR_END
    session.add(
        ShopeeShopMetricsDaily(shop_id=shop.id, day=day, order_type="confirmed", complete=True)
    )
    await session.flush()
    assert await facts_anchor.default_as_of(session, shop.id) is None
    assert await facts_anchor.anchor_day(session, shop.id) == day
    window = await queries.resolve_window(session, shop.id, period="7d")
    assert window is not None and window.end == day
    assert await facts_anchor.last_complete_day(session, shop.id) == day


async def test_anchor_for_names_a_requested_day(session):
    seeded = await seed_shopee_shop(session, materialized=False)
    asked = CUR_END - timedelta(days=3)
    found = await facts_anchor.anchor_for(session, seeded.shop_id, asked)
    assert found is not None and found.day == asked and found.source == "requested"
    assert found.newest == CUR_END
    shopless = await facts_anchor.anchor_for(session, shop_id=make_id(), as_of=asked)
    assert shopless is not None and shopless.source == "requested" and shopless.newest == asked


def make_id():
    import uuid

    return uuid.uuid4()


async def test_funnel_anchor_window_reads_the_one_anchor(session):
    seeded = await seed_shopee_shop(session, materialized=False)
    session.add(
        _daily(
            seeded.shop_id,
            CUR_END + timedelta(days=1),
            "total",
            "all",
            orders=1,
            gmv=1,
            dataset="shop_overview",
        )
    )
    await session.flush()
    window = await funnel.anchor_window(session, seeded.shop_id)
    anchor = await facts_anchor.load_anchor(session, seeded.shop_id)
    assert window is not None and anchor is not None and window.end == anchor.day


def test_old_anchor_paths_are_the_same_objects():
    assert windows.Anchor is facts_anchor.Anchor
    assert windows.choose_anchor is facts_anchor.choose_anchor
    assert windows.ANCHOR_LAG_TOLERANCE_DAYS == facts_anchor.ANCHOR_LAG_TOLERANCE_DAYS
    assert loaders.load_anchor is facts_anchor.load_anchor
    assert loaders.default_as_of is facts_anchor.default_as_of
    assert loaders.choose_shop_anchor is facts_anchor.choose_shop_anchor
    assert loaders.SHOP_OVERVIEW_DAILY == facts_anchor.SHOP_OVERVIEW_DAILY
    assert stored.ORDER_TYPE == facts_anchor.ORDER_TYPE_CONFIRMED


def test_one_anchor_query_path():
    """The window-end fallback chain is written once: the old private copies are gone."""
    for module, name in (
        (queries, "default_anchor"),
        (stored, "last_complete_day"),
        (funnel, "anchor_window_fallback"),
    ):
        assert not hasattr(module, name)
    src = REPO / "backend/src/juli_backend/services/shopee_analytics"
    for file in ("queries.py", "service.py", "funnel.py", "loaders.py", "stored.py"):
        tree = ast.parse((src / file).read_text(encoding="utf-8"))
        defs = {
            n.name for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef | ast.FunctionDef)
        }
        assert not defs & {"default_anchor", "anchor_for", "load_anchor", "last_complete_day"}, file
    assert _chat_latest_day_copies() == {}


async def test_last_complete_day_as_of_bound(session):
    """R1 (D484 Q8): ``as_of`` bounds the last complete day to the window end; without it the
    newest complete day is returned, as before."""
    seeded = await seed_shopee_shop(session, materialized=False)
    for back, complete in ((0, True), (1, False), (2, True), (5, True)):
        session.add(
            ShopeeShopMetricsDaily(
                shop_id=seeded.shop_id,
                day=CUR_END - timedelta(days=back),
                order_type="confirmed",
                complete=complete,
            )
        )
    await session.flush()
    last = facts_anchor.last_complete_day
    assert await last(session, seeded.shop_id) == CUR_END
    assert await last(session, seeded.shop_id, as_of=CUR_END - timedelta(days=1)) == (
        CUR_END - timedelta(days=2)
    )
    assert await last(session, seeded.shop_id, as_of=CUR_END - timedelta(days=6)) is None


def _filters_complete(comp: ast.comprehension) -> bool:
    return any(
        isinstance(n, ast.Constant) and n.value == "complete"
        for cond in comp.ifs
        for n in ast.walk(cond)
    )


def _inline_latest_day(tree: ast.AST) -> list[int]:
    """Lines of an inline latest-day copy: ``max(... for r in rows if r["complete"] ...)``, or
    the two-step shape ``done = [r for r in rows if r["complete"]]`` then ``max(... for r in
    done)`` (the old chains.py copy)."""
    filtered = set()  # names bound to a comprehension that keeps the complete rows
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(
            node.value, ast.ListComp | ast.GeneratorExp | ast.SetComp
        ):
            if any(_filters_complete(c) for c in node.value.generators):
                filtered |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    out = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "max"):
            continue
        for gen in (a for a in node.args if isinstance(a, ast.GeneratorExp | ast.ListComp)):
            for comp in gen.generators:
                from_filtered = isinstance(comp.iter, ast.Name) and comp.iter.id in filtered
                if _filters_complete(comp) or from_filtered:
                    out.append(node.lineno)
    return out


def test_the_scan_sees_both_copy_shapes() -> None:
    """The scanner flags the one-step and the two-step copy, and not a plain max."""
    one = 'x = max((r["day"] for r in rows if r["complete"]), default=None)'
    two = 'done = [r for r in rows if r["complete"]]\nx = max(r["day"] for r in done)'
    plain = 'x = max((r["day"] for r in rows), default=None)'
    assert _inline_latest_day(ast.parse(one)) == [1]
    assert _inline_latest_day(ast.parse(two)) == [2]
    assert _inline_latest_day(ast.parse(plain)) == []


def _chat_latest_day_copies() -> dict[str, list[int]]:
    """R1: Chat's latest day comes from ``facts.anchor.last_complete_day`` (through
    ``DataPort.last_complete_day``); the analytics_agent modules that keep an inline copy."""
    src = REPO / "backend/src/juli_backend/services/analytics_agent"
    files = sorted(src.rglob("*.py"))
    assert len(files) > 20  # the scan inspects the package, not an empty glob
    found = {}
    for file in files:
        tree = ast.parse(file.read_text(encoding="utf-8"))
        defs = {
            n.name for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef | ast.FunctionDef)
        }
        assert not defs & {"default_anchor", "load_anchor"}, file
        if lines := _inline_latest_day(tree):
            found[file.name] = lines
    return found
