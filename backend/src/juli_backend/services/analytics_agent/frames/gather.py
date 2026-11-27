"""PROTOTYPE reads for the voucher and ads frames: every figure from the existing services (the
analytics view, `ServiceData`, the builder's `evaluate_versions`, the recommendation engine).
Read-only: each session is rolled back; nothing is saved.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from juli_backend.services.analytics_agent.data_service import ServiceData, SessionFactory


def _f(x: Any) -> float | None:
    return None if x is None else float(x)


async def latest_day(factory: SessionFactory, shop: uuid.UUID) -> date | None:
    from juli_backend.services.shopee_analytics import loaders

    async with factory() as s:
        return await loaders.default_as_of(s, shop)


async def voucher_inputs(
    factory: SessionFactory,
    shop: uuid.UUID,
    a: date,
    b: date,
    specs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Shop facts on [a, b] + the engine's forecast of each voucher version in `specs`
    (builder `VoucherSpec` fields)."""
    from juli_backend.services.shopee_builder import service as builder
    from juli_backend.services.shopee_builder import specs as sp
    from juli_backend.services.shopee_profit.ladder import components_of
    from juli_backend.services.shopee_profit.order_profit import counts_in_sales

    data = ServiceData(factory, shop)
    ov = await data.overview(a, b)
    sm = ov.get("shop_metrics") or {}
    sprof = ov.get("shop_profit") or {}
    vf = await data.voucher_figures(a, b)
    async with factory() as s:
        env = await data._reco_env(s, a, b)
        await s.rollback()
        orders: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"value": Decimal(0), "contrib": Decimal(0), "known": True, "fee": Decimal(0)}
        )
        pairs = list(env.view.pairs) if env is not None else []
        for ln, pb in pairs:
            if not counts_in_sales(ln) or str(ln.status).lower().endswith("cancelled"):
                continue
            o = orders[ln.order_id]
            o["value"] += ln.order_value
            if pb.excluded_reason is not None or pb.contribution is None:
                o["known"] = False
            else:
                o["contrib"] += pb.contribution
        comp = components_of(pairs)
        engine: dict[str, Any] = {"versions": []}
        if specs:
            parsed = [sp.VoucherSpec(kind="voucher", **x) for x in specs]
            now = datetime.now(UTC).replace(tzinfo=None)
            try:
                engine = await builder.evaluate_versions(s, shop, parsed, as_of=None, now=now)
            except Exception as exc:  # the frame shows "Chưa ước tính được" + reason
                engine = {"versions": [], "error": f"{type(exc).__name__}: {exc}"[:200]}
            finally:
                await s.rollback()
    known = [o for o in orders.values() if o["known"]]
    kv = sum((o["value"] for o in known), Decimal(0))
    return {
        "window": (a, b),
        "orders": sm.get("orders"),
        "gmv": sm.get("gmv"),
        "aov": sm.get("aov"),
        "order_values": sorted(float(o["value"]) for o in orders.values()),
        "known_orders": len(known),
        "margin_rate": float(sum((o["contrib"] for o in known), Decimal(0)) / kv) if kv else None,
        "fee_rate": float(comp["fees"] / comp["net_revenue_known"])
        if comp["net_revenue_known"]
        else None,
        "known_share_label": sprof.get("label"),
        "known_gmv_share_pct": sprof.get("gmv_share_pct"),
        "voucher": vf,
        "engine": engine,
    }


async def ads_inputs(
    factory: SessionFactory, shop: uuid.UUID, a: date, b: date, max_cards: int = 3
) -> dict[str, Any]:
    """Per campaign: own-product figures (#121) and Shopee's; the engine's ads cards."""
    from juli_backend.services.analytics_agent.cards_service import _brief
    from juli_backend.services.shopee_recommendations import result_store, versions
    from juli_backend.services.shopee_recommendations.cards import build_card
    from juli_backend.services.shopee_recommendations.evaluate import campaign_profile
    from juli_backend.services.shopee_recommendations.loader import load_env
    from juli_backend.services.shopee_recommendations.service import build_candidates

    data = ServiceData(factory, shop)
    ov = await data.overview(a, b)
    sprof = ov.get("shop_profit") or {}
    groups: dict[str, dict[str, Any]] = {}
    async with factory() as s:
        env = await data._reco_env(s, a, b)
        await s.rollback()
        days = Decimal(env.window_days) if env is not None else Decimal(1)
        for c in env.view.ads.campaigns if env is not None else []:
            prof = campaign_profile(env, c.key)
            if prof is None:
                continue
            gid = " ".join(str(c.name or c.key).casefold().split())
            g = groups.setdefault(
                gid,
                {
                    "keys": [],
                    "name": c.name or c.key,
                    "spend": Decimal(0),
                    "gmv_shopee": Decimal(0),
                    "gmv_own": Decimal(0),
                    "orders_shopee": Decimal(0),
                    "before_ads": Decimal(0),
                    "rate_w": Decimal(0),
                    "items": defaultdict(Decimal),
                    "own_known": True,
                    "rate_known": True,
                    "running": False,
                },
            )
            g["keys"].append(c.key)
            g["running"] = g["running"] or bool(c.running)
            g["spend"] += c.spend
            g["gmv_shopee"] += c.gmv or 0
            g["orders_shopee"] += c.orders or 0
            for it, sp_ in (c.products or {}).items():
                g["items"][it] += sp_
            if not prof["direct_known"]:
                g["own_known"] = False
                continue
            own = prof["direct_per_day"] * days
            g["gmv_own"] += own
            if prof["rate"] is None:
                g["rate_known"] = False
            else:
                g["before_ads"] += own * prof["rate"]
                g["rate_w"] += own
        products = env.view.profit.products if env is not None else {}
        shop_be = _f(env.view.profit.break_even_roas) if env is not None else None
        names = {k: env.name(k) for k in products} if env is not None else {}
    rows = []
    for g in groups.values():
        if g["spend"] <= 0:
            continue
        its = [i for i in g["items"] if i in products]
        p_gmv = sum((products[i].gmv for i in its), Decimal(0))
        p_ord = sum((Decimal(products[i].orders or 0) for i in its), Decimal(0))
        aov_own = (p_gmv / p_ord) if p_ord else None
        rate = (g["before_ads"] / g["rate_w"]) if g["rate_w"] and g["rate_known"] else None
        own_orders = (g["gmv_own"] / aov_own) if aov_own and g["own_known"] else None
        ppo = aov_own * rate if (aov_own is not None and rate is not None) else None
        cpa = g["spend"] / own_orders if own_orders else None
        profit = (
            own_orders * (ppo - cpa)
            if own_orders is not None and ppo is not None and cpa is not None
            else (-g["spend"] if g["own_known"] and g["gmv_own"] == 0 else None)
        )
        rows.append(
            {
                "keys": g["keys"],
                "name": g["name"],
                "running": g["running"],
                "spend": float(g["spend"]),
                "gmv_own": float(g["gmv_own"]) if g["own_known"] else None,
                "gmv_shopee": float(g["gmv_shopee"]),
                "orders_shopee": float(g["orders_shopee"]),
                "roas_own": float(g["gmv_own"] / g["spend"]) if g["own_known"] else None,
                "roas_shopee": float(g["gmv_shopee"] / g["spend"]),
                "aov_own": _f(aov_own),
                "own_orders": _f(own_orders),
                "profit_per_order": _f(ppo),
                "cpa": _f(cpa),
                "break_even": float(1 / rate) if rate else None,
                "break_even_scope": None if rate else "cả shop",
                "ads_profit": _f(profit),
                "items": [names.get(i, i) for i in sorted(its, key=lambda i: -g["items"][i])][:3],
                "days": int(days),
            }
        )
    for r in rows:
        if r["break_even"] is None and shop_be is not None:
            r["break_even"] = shop_be
    # the engine's ads cards (the daily generation's candidates, built read-only)
    cards: list[dict[str, Any]] = []
    as_of = b
    async with factory() as s:
        try:
            renv = await load_env(
                s, shop, as_of=as_of, now=datetime(as_of.year, as_of.month, as_of.day, 12)
            )
            cands, _ = await build_candidates(s, shop, renv) if renv else ([], {})
        finally:
            await s.rollback()
        now = datetime(as_of.year, as_of.month, as_of.day, 12)
        pool = [c for c in cands if c.kind.startswith("ads_")]
        if not pool and renv is not None:  # no daily ads card: the ads generators per campaign
            pool = _generated_ads(renv)
        for cand in pool[: max_cards * 2]:
            try:
                card = build_card(renv, cand, now=now)
                if card is None:
                    cards.append(
                        {
                            "kind": cand.kind,
                            "campaign_key": cand.campaign_key,
                            "refused": "engine_refused",
                        }
                    )
                    continue
                card["versions"] = versions.build_versions(renv, cand, card, now=now)
                blocks = await result_store.compute_many(
                    s, shop, renv, [result_store.Job(card)], now=now
                )
                result_store.write_into(card, blocks[0])
                cards.append(
                    {"kind": cand.kind, "campaign_key": cand.campaign_key, "card": _brief(card)}
                )
            except Exception as exc:
                cards.append(
                    {
                        "kind": cand.kind,
                        "campaign_key": cand.campaign_key,
                        "refused": f"{type(exc).__name__}",
                    }
                )
            finally:
                await s.rollback()
    return {
        "window": (a, b),
        "campaigns": sorted(rows, key=lambda r: -r["spend"]),
        "ad_spend": _f((ov.get("shop_metrics") or {}).get("ad_spend")),
        "known_share_label": sprof.get("label"),
        "known_gmv_share_pct": sprof.get("gmv_share_pct"),
        "shop_break_even": shop_be,
        "cards": cards,
    }


def _generated_ads(env: Any) -> list[Any]:
    """The engine's ads generators (the same `GENERATORS` Chat's `engine_card` falls back to) on
    each running campaign's top product, then add-product on the top products without ads."""
    from juli_backend.services.shopee_recommendations.generators import (
        gen_ads_add_product,
        gen_ads_budget,
        gen_ads_for_roas,
    )
    from juli_backend.services.shopee_recommendations.service import apply_acceptance_defaults

    out: list[Any] = []
    seen: set[tuple[str, str | None]] = set()

    def add(cands: list[Any]) -> None:
        for c in cands or []:
            k = (c.kind, c.campaign_key or (c.items[0] if c.items else None))
            if k in seen:
                continue
            seen.add(k)
            apply_acceptance_defaults(env, c)
            out.append(c)

    for c in sorted(env.view.ads.campaigns, key=lambda c: -c.spend):
        if not c.running or not c.products:
            continue
        top = max(c.products, key=lambda i: c.products[i])
        for gen in (gen_ads_for_roas, gen_ads_budget):
            try:
                add(gen(env, None, top))
            except Exception:  # a generator that needs a critical item
                continue
    prods = sorted(env.view.profit.products.items(), key=lambda kv: -(kv[1].gmv or 0))[:5]
    for item, _p in prods:
        try:
            add(gen_ads_add_product(env, None, item))
        except Exception:
            continue
    return out


__all__ = ["ads_inputs", "latest_day", "voucher_inputs"]
