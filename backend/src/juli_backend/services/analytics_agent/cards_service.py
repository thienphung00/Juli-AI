"""`CardEnginePort` over Juli's recommendation engine (read-only; nothing is persisted).

G3 (owner #112): a card Chat drafts goes through the daily job's own path for every kind -- the
daily generation's candidate of exactly the kind asked for, else that kind's generator
(`generators.candidates_for`), then `service.build_one` (the card, its title by the kind's own
rule, its versions) and `service.store_results` (the engine result of each version). Never
persisted: the session is read-only and rolled back; the seller's "Gửi vào Đề xuất" creates it.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

from juli_backend.services.analytics_agent import registry_reads
from juli_backend.services.analytics_agent.data_service import SessionFactory

#: the card list's status label of an expired card (apps/demo ``STATUS_LABEL.expired``)
EXPIRED_LABEL = "Hết hạn"


class ServiceCardEngine:
    def __init__(
        self,
        factory: SessionFactory,
        shop_id: uuid.UUID,
        *,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        """``now``: the real clock (Chat's run clock). F5 (owner #288): old data is judged on it,
        as the builder judges it (``loader.forecast_stale``); without one (a replay, a test) the
        clock is ``as_of`` 12:00, the day the read is pinned to."""
        self._f, self.shop = factory, shop_id
        self._clock = now
        self._cache: dict[date, tuple[Any, list[Any]]] = {}

    def _now(self, as_of: date) -> datetime:
        """The clock the env, the cards and their results are read on: the real one (naive UTC,
        as the builder's routes pass it), else ``as_of`` 12:00."""
        if self._clock is None:
            return datetime(as_of.year, as_of.month, as_of.day, 12)
        t = self._clock()
        return t.astimezone(UTC).replace(tzinfo=None) if t.tzinfo is not None else t

    def allowed_kinds(self, metric: str) -> tuple[str, ...]:
        from juli_backend.services.shopee_recommendations.kinds import allowed_for_metric

        return allowed_for_metric(metric)

    def needs_item(self, kind: str) -> bool:
        """Does the kind's generator need a product? An unknown kind cannot be filled at all."""
        from juli_backend.services.shopee_recommendations.generators import GENERATORS

        return GENERATORS[kind][1] if kind in GENERATORS else True

    async def _env(self, as_of: date) -> tuple[Any, list[Any]]:
        if as_of in self._cache:
            return self._cache[as_of]
        from juli_backend.services.shopee_recommendations.loader import load_env
        from juli_backend.services.shopee_recommendations.service import build_candidates

        async with self._f() as s:
            try:
                env = await load_env(s, self.shop, as_of=as_of, now=self._now(as_of))
                cands, _crit = await build_candidates(s, self.shop, env) if env else ([], {})
            finally:
                await s.rollback()
        self._cache[as_of] = (env, cands)
        return env, cands

    async def _stored(self, env: Any, kind: str, item: str | None) -> dict[str, Any] | None:
        """The newest open card of (kind, item) whose stored results are all fresh on ``env``."""
        from sqlalchemy import select

        from juli_backend.models.models import ActionCard
        from juli_backend.models.shop_proposals import ShopProposal
        from juli_backend.services.shopee_recommendations import result_store, store, versions

        async with self._f() as s:
            try:
                ids = await s.scalars(
                    select(ShopProposal.id)
                    .join(ActionCard, ActionCard.id == ShopProposal.id)
                    .where(
                        ShopProposal.shop_id == self.shop,
                        ActionCard.status == store.CARD_STATUS,
                        ShopProposal.status.in_(list(result_store.OPEN)),
                    )
                    .order_by(ShopProposal.created_at.desc())
                )
                for card_id in ids.all():
                    card = await store.card_payload(s, self.shop, card_id)
                    if card is None or card.get("change_kind") != kind:
                        continue
                    if item is not None and item not in result_store.scope_items(card):
                        continue
                    live = [
                        int(v["version"])
                        for v in versions.versions_of(card)
                        if v.get("status") != versions.STATUS_REFUSED
                    ]
                    if live and all(
                        result_store.is_fresh(result_store.version_result(card, n), env, card)
                        for n in live
                    ):
                        return _brief(card)
                return None
            finally:
                await s.rollback()

    async def stored_card(self, code: str) -> dict[str, Any]:
        """T4: the seller's own card by code, with its stored results laid over (never recomputed).
        Another shop's code, a withdrawn card or an unknown one is just ``ok: False``. A card that
        expired unanswered is found, its title marked with the status the card list shows
        (``Hết hạn``, b1201d-fix1 D6)."""
        from sqlalchemy import select

        from juli_backend.models.shop_proposals import ShopProposal
        from juli_backend.services.shopee_recommendations import codes, store

        parsed = codes.parse_code(code)
        if parsed is None:
            return {"ok": False}
        async with self._f() as s:
            try:
                p = await s.scalar(
                    select(ShopProposal).where(
                        ShopProposal.shop_id == self.shop, ShopProposal.code == parsed[0]
                    )
                )
                if p is None:
                    return {"ok": False}
                expired = str(p.id) in await store.expired_card_ids(s, self.shop)
                if p.status in ("withdrawn", "superseded") and not expired:
                    return {"ok": False}
                card = await store.card_payload(s, self.shop, p.id)
                if card is None:
                    return {"ok": False}
                out = {**card, "code": parsed[0]}
                if expired:
                    out["title"] = f"{card.get('title') or ''} · {EXPIRED_LABEL}".lstrip(" ·")
                return {"ok": True, "card": out, "status": "expired" if expired else p.status}
            finally:
                await s.rollback()

    async def engine_card(self, kind: str, item: str | None, as_of: date) -> dict[str, Any]:
        """The card of (kind, item) through the daily job's own path (owner #112, every kind):
        the daily generation's candidate of exactly that kind, else the kind's generator
        (``generators.candidates_for``) -> ``service.build_one`` (card + versions) ->
        ``service.store_results`` (the engine result per version). Read-only: never saved here;
        the draft becomes a card in Đề xuất only when the seller sends it."""
        from juli_backend.services.shopee_recommendations import (
            generators,
            service,
            trigger_adapter,
        )

        env, cands = await self._env(as_of)
        if env is None:
            return {"ok": False, "reason": "no_shopee_data"}
        from juli_backend.services.analytics_agent.step4 import VOUCHER_KINDS

        # #137 (7): a voucher plan is new options for the plan window, priced now; the stored
        # card of the kind is named beside them (resolve_action), never instead of them
        kept = None if kind in VOUCHER_KINDS else await self._stored(env, kind, item)
        if kept is not None:  # F2: the forecast the seller's screens show, never a second one
            return {"ok": True, "kind": kind, "item": item, "source": "stored_card", "card": kept}
        try:
            mine, source = generators.candidates_for(env, cands, kind, item)
        except Exception as exc:  # a generator that needs a critical item
            return {"ok": False, "reason": f"generator_error:{type(exc).__name__}"}
        if not mine:
            return {"ok": False, "reason": source}
        now = self._now(as_of)
        card = service.build_one(env, mine[0], now=now)
        if card is None:
            return {"ok": False, "reason": "engine_refused"}
        if card.get("change_kind") != kind:  # C1: never a card of another kind
            return {"ok": False, "reason": "kind_mismatch"}
        trigger_adapter.tag(mine[0], card)
        async with self._f() as s:
            try:
                await service.store_results(s, self.shop, env, [card], now=now)
            finally:
                await s.rollback()
        dated_stale(card, env)
        return {"ok": True, "kind": kind, "item": item, "source": source, "card": _brief(card)}

    async def plan_base(
        self, kind: str, card: dict[str, Any], as_of: date
    ) -> dict[str, Any] | None:
        """D2: what a voucher card stands on, read on the SAME env the card was computed on: per
        version the share of the scope's orders at / over its minimum (the order value the engine
        and Phân tích use: ``adapters.order_values``, the counted lines' value per order), the cost
        per use and the profit per order at the minimum without / with it (the minimum × the
        scope's contribution rate before ads, after giá vốn, fees and vouchers); the scope's
        orders, AOV and that rate; Shopee's % fee rate of its products; the window's voucher
        orders and cost (the tabs' view); the known-cost coverage; the assumptions (F3 evidence).
        None for a non-voucher kind or a shop without data."""
        from decimal import Decimal

        from pydantic import TypeAdapter, ValidationError

        from juli_backend.services.analytics_agent import step4
        from juli_backend.services.analytics_agent.data_service import voucher_figures_of
        from juli_backend.services.shopee_analytics.shared import shop_profit_of
        from juli_backend.services.shopee_builder import specs as sp
        from juli_backend.services.shopee_builder.engine_families import adapters

        if kind not in step4.VOUCHER_KINDS:
            return None
        env, _ = await self._env(as_of)
        if env is None:
            return None
        per: dict[str, dict[str, Any]] = {}
        scope: list[str] | None = None
        for v in card.get("versions") or []:
            try:
                spec: Any = TypeAdapter(sp.VersionSpec).validate_python(
                    (v.get("result") or {}).get("_spec")
                )
            except ValidationError:
                continue
            if not isinstance(spec, sp.VoucherSpec):
                continue
            facts = adapters.voucher_facts(spec, env)
            if scope is None:
                scope = list(spec.item_ids or [])
            if facts.aov_now is None or facts.aov_now <= 0:
                continue
            rate = (
                None if facts.profit_per_order is None else facts.profit_per_order / facts.aov_now
            )
            without = None if rate is None else Decimal(spec.min_spend) * rate
            per[str(v.get("label"))] = {
                "share_at_or_above": facts.qualifying_share,
                "per_use": facts.per_use,
                "profit_per_order_without": without,
                "profit_per_order_with": None if without is None else without - facts.per_use,
            }
        lines = adapters.sales_lines(env, scope or None)
        values = adapters.order_values(lines)
        n = len(values)
        gmv = sum(values.values(), Decimal(0))
        items = scope or sorted(env.view.profit.products)
        vf = voucher_figures_of(env.view)
        rec = next(
            (v for v in card.get("versions") or [] if v.get("recommended")),
            (card.get("versions") or [None])[0],
        )
        levels = (((rec or {}).get("result") or {}).get("forecast") or {}).get("evidence_levels")
        w = env.view.window
        return {
            "window": step4.window_fig(w.start, w.end),
            "orders": n,
            "aov": registry_reads.aov(gmv, n) if n else None,
            "margin_rate": self._margin_rate(env, set(values)) if n else None,
            "fee_rate": adapters.combo_fee_rate(env, items) if items else None,
            "voucher_orders": vf["orders"],
            "voucher_cost": vf["cost"],
            "known_cost_vi": shop_profit_of(env.view).label,
            "assumptions_vi": step4.evidence_vi(list(levels or [])),
            "versions": per,
        }

    @staticmethod
    def _margin_rate(env: Any, order_ids: set[str]) -> float | None:
        """The scope's Biên đóng góp: the registry ``margin_contribution`` (Lợi nhuận đóng góp ÷
        doanh thu thực of the known orders), not the profit per order over the GMV."""
        from juli_backend.services.shopee_profit import ladder

        pairs = [(ln, pb) for ln, pb in env.view.pairs if ln.order_id in order_ids]
        rate = ladder.ladder_of(pairs, ads_spend=None, basis=env.view.pairs).get(
            "margin_contribution"
        )
        return None if rate is None else float(rate)

    async def build_custom(self, spec: dict[str, Any], as_of: date) -> dict[str, Any]:
        """A card from a typed Tự tạo spec (the builder's own validation and translation, then the
        same evaluation as `engine_card`). Reads only; nothing is saved.

        F12 / F13: a new Dịch vụ hiển thị Sản phẩm campaign (``ads_new``) is read exactly as the
        builder's Ads tab reads it (``ads_builder.build``): on the shop's own window anchor (the
        newest data day every screen shares), not Chat's ``as_of``, so the draft's forecast is the
        builder's for the same request."""
        from pydantic import TypeAdapter, ValidationError

        from juli_backend.services.shopee_builder import service as bsvc
        from juli_backend.services.shopee_builder import specs as sp
        from juli_backend.services.shopee_builder.context import SpecRefused
        from juli_backend.services.shopee_builder.translate import to_variant
        from juli_backend.services.shopee_recommendations import manual, service, versions

        try:
            parsed: Any = TypeAdapter(sp.VersionSpec).validate_python(spec)
        except ValidationError:
            return {"ok": False, "reason": "invalid_spec"}
        now = self._now(as_of)
        anchor = None if isinstance(parsed, sp.AdsNewSpec) else as_of
        async with self._f() as s:
            try:
                ctx = await bsvc.build_context(s, self.shop, [parsed], as_of=anchor, now=now)
                try:
                    tr = to_variant(parsed, ctx)
                except SpecRefused as exc:
                    return {"ok": False, "reason": exc.code}
                card, why = manual.build_variant(ctx.env, tr.variant, now=now)
                if card is None:
                    return {"ok": False, "reason": (why or {}).get("code", "refused")}
                cand = manual.candidate_of(tr.variant)
                card["versions"] = versions.build_versions(ctx.env, cand, card, now=now)
                if isinstance(parsed, sp.AdsNewSpec):
                    # the builder's "Chọn" spec rides on the version (as ``builder.choose`` saves
                    # it): a new campaign has no candidate to rebuild one from
                    for v in card["versions"]:
                        v["spec"] = sp.as_json(parsed)
                await service.store_results(s, self.shop, ctx.env, [card], now=now)
            finally:
                await s.rollback()
        dated_stale(card, ctx.source_env or ctx.env)
        return {"ok": True, "kind": card.get("change_kind") or tr.card_kind, "card": _brief(card)}


def dated_stale(card: dict[str, Any], env: Any) -> None:
    """F5 (owner #288): a version Juli has no figure for because the data is old says so with its
    day, "Đơn hàng đến dd/mm" (``reasons.stale_reason`` on ``loader.forecast_stale``, the one rule
    the builder uses), never the undated sentence a refused version stores (its code only). In
    place; a version for another reason is left as it is."""
    from juli_backend.services.shopee_builder.reasons import stale_reason
    from juli_backend.services.shopee_recommendations.loader import forecast_stale

    marker = forecast_stale(env)
    if marker is None:
        return
    said = stale_reason(marker)
    blocks = [card.get("forecast")]
    for v in card.get("versions") or []:
        res = v.get("result") or {}
        blocks += [res.get("forecast"), v.get("forecast")]
    for fc in blocks:
        if isinstance(fc, dict) and fc.get("reason_code") == said["reason_code"]:
            fc["reason_text"] = said["reason_text"]


def _brief(card: dict[str, Any]) -> dict[str, Any]:
    keep = {
        k: card.get(k)
        for k in (
            "title",
            "family",
            "kind",
            "change_kind",
            "scope",
            "candidate_extra",
            "wiring_key",
            "reason",
            "trigger_type",
            "trigger_metric",
            "subject",
            "target",
            "metric",
            "inputs",
            "certain",
            "predicted",
            "forecast",
            "plan",
            "floors",
            "warnings",
        )
    }
    keep["versions"] = [
        {k: v.get(k) for k in ("label", "inputs", "result", "recommended", "default")}
        # F12: a version's builder spec ("Chọn"'s) travels with the draft, so "Gửi" saves it
        | ({"spec": v["spec"]} if v.get("spec") else {})
        for v in card.get("versions") or []
    ]
    return json.loads(json.dumps(keep, default=str, ensure_ascii=False))
