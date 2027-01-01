"""`DataPort` over the analytics services and named read-only queries.

The shop is bound here, never by a model. Every call opens its own read-only session from
`read_session_factory` and rolls it back; nothing is written. Chains' numbers come from the
analytics service where it has them (overview, metric_view, channel_split, critical); the daily
series the chains need (shop / source / product rows, stock history, open cards) are named SELECTs.
"""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.services.analytics_agent import gold_reads, registry_reads
from juli_backend.services.analytics_agent.gold_reads import ReadScope
from juli_backend.services.analytics_agent.types import TIKTOK_UNKNOWN_REASON
from juli_backend.services.capabilities import reads_seller_centre
from juli_backend.services.metrics.registry import REASON_ADS_SCOPE_MISSING, Level, Platform
from juli_backend.services.shopee_analytics import ads_gate
from juli_backend.services.shopee_analytics.catalog import DELETED_PRODUCT_NAME
from juli_backend.services.shopee_recommendations import store

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]

#: registry id -> the key of a `shop_daily` row (the chains' day-row shape)
_SHOP_DAY_KEYS = {
    "gmv": "gmv",
    "orders": "orders",
    "units": "units",
    "views": "views",
    "clicks": "clicks",
    "cost_ads": "ads_spend",
    "placed_ad_gmv": "ads_gmv",
}


#: the explicit unknown a TikTok shop's voucher / affiliate / KOL readers give (never 0)
UNKNOWN_ENTITY: dict[str, Any] = {
    "orders": None,
    "gmv": None,
    "cost": None,
    "unknown": TIKTOK_UNKNOWN_REASON,
}
_TAB = "trang_shop"  # Tab cửa hàng on TikTok: shown, never added into the shop total


def _null_profit(body: dict[str, Any], kind: str) -> dict[str, Any]:
    """W3-Q5: the profit-needs-ads fields of a service body set to None (the screens' own table,
    `ads_gate.SPECS`), whatever the registry says today: the data decides here."""
    for path, names in ads_gate.SPECS[kind]:
        ads_gate._walk(body, [x for x in path.split(".") if x], names)
    body["unavailable"] = {
        **body.get("unavailable", {}),
        "ads": REASON_ADS_SCOPE_MISSING,
        "profit": REASON_ADS_SCOPE_MISSING,
        "margin": REASON_ADS_SCOPE_MISSING,
    }
    return body


def _null_margin_cells(body: dict[str, Any]) -> dict[str, Any]:
    for block in [body.get("total"), *body.get("channels", []), *body.get("products", [])]:
        if isinstance(block, dict):
            for key in ("now", "prev", "change", "impact"):
                if key in block:
                    block[key] = None
    body["unavailable"] = {**body.get("unavailable", {}), "margin": REASON_ADS_SCOPE_MISSING}
    return body


def _fold(text_: str) -> str:
    """Lower-case without accents ("Găng" -> "gang")."""
    d = unicodedata.normalize("NFD", text_.casefold().replace("đ", "d"))
    return "".join(c for c in d if unicodedata.category(c) != "Mn")


def is_deleted_name(name: str | None) -> bool:
    """Shopee's placeholder name of a deleted listing (never offered as a product)."""
    return name is not None and _fold(name) == _fold(DELETED_PRODUCT_NAME)


def merge_campaigns(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per campaign: rows with the same key, then rows with the same name (a campaign
    split over several report segments), are summed; the latest name wins. ROAS and ROAS hoà vốn
    are the registry's, evaluated on the sums. A campaign with no spend has no row."""
    from decimal import Decimal

    from juli_backend.services.analytics_agent.registry_reads import (
        campaign_profit_after_ads,
        roas_break_even,
        roas_direct,
    )

    groups: dict[str, dict[str, Any]] = {}
    for r in raw:
        gid = " ".join(str(r["name"]).casefold().split()) or str(r["key"])
        g = groups.setdefault(
            gid,
            {
                "keys": [],
                "spend": Decimal(0),
                "gmv": Decimal(0),
                "before_ads": Decimal(0),
                "items": {},
                "own_orders": Decimal(0),
                "gmv_all": Decimal(0),
                "ppo_x_orders": Decimal(0),
                "ppo_orders": Decimal(0),
                "running": None,
                "under_budget_days": [],
                "known_cost_vi": None,
            },
        )
        for item, sp in (r.get("items") or {}).items():
            g["items"][item] = g["items"].get(item, Decimal(0)) + Decimal(str(sp))
        g["keys"].append(r["key"])
        g["name"] = r["name"]
        g["spend"] += Decimal(str(r["spend"]))
        g["gmv"] = (
            None if g["gmv"] is None or r["gmv"] is None else g["gmv"] + Decimal(str(r["gmv"]))
        )
        g["before_ads"] = (
            None
            if g["before_ads"] is None or r["before_ads"] is None
            else g["before_ads"] + Decimal(str(r["before_ads"]))
        )
        # owner #121 (D1): own orders are Shopee's direct_order, summed; an unknown is never 0
        g["own_orders"] = _sum_opt(g["own_orders"], r.get("own_orders", None))
        g["gmv_all"] = _sum_opt(g["gmv_all"], r.get("gmv_all", None))
        ppo, n = r.get("profit_per_order"), r.get("own_orders")
        if ppo is not None:  # profit per order, weighted by own orders where they are known
            g.setdefault("ppo_any", Decimal(str(ppo)))
            if n is not None:
                g["ppo_x_orders"] += Decimal(str(ppo)) * Decimal(str(n))
                g["ppo_orders"] += Decimal(str(n))
        if r.get("running") is not None:
            g["running"] = bool(g["running"]) or bool(r["running"])
        g["under_budget_days"] += list(r.get("under_budget_days") or [])
        g["known_cost_vi"] = r.get("known_cost_vi") or g["known_cost_vi"]
    out = []
    for g in groups.values():
        if g["spend"] <= 0:
            continue
        before = g["before_ads"]
        out.append(
            {
                "key": g["keys"][0],
                "name": g["name"],
                "spend": g["spend"],
                "gmv": g["gmv"],
                "roas": None if g["gmv"] is None else roas_direct(g["gmv"], g["spend"]),
                "break_even": roas_break_even(g["gmv"], before)
                if before is not None and g["gmv"] is not None
                else None,
                "profit_after_ads": None
                if before is None
                else campaign_profit_after_ads(before, g["spend"]),
                # the products the campaign spends on, biggest spend first (ads report by product)
                "items": sorted(g["items"], key=lambda k: -g["items"][k])[:5],
                **_own_figures(g),
            }
        )
    return out


def _sum_opt(acc: Any, v: Any) -> Any:
    """A sum that stays None once one part is unknown (missing is never 0)."""
    return None if acc is None or v is None else acc + Decimal(str(v))


def _own_figures(g: dict[str, Any]) -> dict[str, Any]:
    """D1 (owner #121): the campaign's own-product figures on the merged sums -- own orders
    (Shopee's direct_order), Shopee's all-credited ROAS, profit per order of the own products
    (``integrate.campaign_profit_per_order``, weighted by own orders), running, under-budget
    days and the known-cost coverage."""
    from juli_backend.services.analytics_agent.registry_reads import roas_direct

    ppo = registry_reads.profit_per_order(g["ppo_x_orders"], g["ppo_orders"])
    if ppo is None:  # no own-order weights: the one per-order figure seen, if any
        ppo = g.get("ppo_any")
    gmv_all = g["gmv_all"]
    return {
        "own_orders": g["own_orders"],
        "roas_shopee": None if gmv_all is None else roas_direct(gmv_all, g["spend"]),
        "profit_per_order": ppo,
        "running": g["running"],
        "under_budget_days": sorted(g["under_budget_days"], key=lambda d: d["day"]),
        "known_cost_vi": g["known_cost_vi"],
    }


SHOP_SCOPE_VI = "cả shop"


def apply_shop_break_even(rows: list[dict[str, Any]], shop_be: Any) -> list[dict[str, Any]]:
    """A campaign whose own ROAS hoà vốn is unknown takes the shop's (the same figure as Tổng quan)
    and says so: `break_even_scope` = "cả shop". The campaign's own value is never replaced."""
    if shop_be is None:
        return rows
    for r in rows:
        if r.get("break_even") is None:
            r["break_even"] = float(shop_be)
            r["break_even_scope"] = SHOP_SCOPE_VI
    return rows


#: why a product's profit is "—" although its giá vốn is entered (`hidden_reason`)
HIDDEN_NOT_PAID_OUT = "orders_not_paid_out"
HIDDEN_COGS_MISSING = "cogs_missing"


def hidden_reason(p: Any) -> str | None:
    """None when the profit shows. Else the known-share rule (`product_profit_reliable` false):
    a missing giá vốn is its own reason; every other cause is a sale Shopee has not paid out yet
    (no income / settlement row, so its fees are unknown), never "giá vốn đã đủ"."""
    from juli_backend.services.shopee_profit.shop_profit import product_profit_reliable

    if product_profit_reliable(p) or not p.ads_known:
        return None
    return HIDDEN_COGS_MISSING if "cogs" in p.missing else HIDDEN_NOT_PAID_OUT


def _product_break_even(p: Any) -> dict[str, Any]:
    """The product's contribution before ads and ROAS hoà vốn, as the cards show them
    (`ProductProfit.contribution` / `.break_even_roas`)."""
    from juli_backend.services.shopee_analytics.fmt import ratio
    from juli_backend.services.shopee_profit.shop_profit import (
        product_break_even_roas_shown,
        product_contribution_shown,
    )

    return {  # R1: "—" (None) outside the product's 70-100 % known share
        "contribution_before_ads": product_contribution_shown(p),
        "break_even_roas": ratio(product_break_even_roas_shown(p), 2),
    }


def _ads_components(view: Any, split: dict[str, Any]) -> dict[str, Decimal | None]:
    """The registry components `channel_profit_ads` reads, minus the ads spend: the Theo kênh
    table's own (`channel_split.channel_components` over the split's profit table: the Quảng cáo
    share is the capped part, v10 §6.7 rule 2), so Chat, the table and the export take the ads'
    profit on one share. No profit table (TikTok, D396): the funnel rows, which have no overlap
    there. A shop with no affiliate row has 0 affiliate GMV; an affiliate row whose GMV is
    unknown stays None (the registry returns None over a None operand, and 0 would inflate the
    ads share)."""
    from juli_backend.services.shopee_analytics.channel_split import channel_components
    from juli_backend.services.shopee_profit.ladder import components_of

    def dec(v: Any) -> Decimal | None:
        return None if v is None else Decimal(str(v))

    table = split.get("profit_split")
    if table is not None and {"ads", "affiliate"} <= set(table.get("rows") or {}):
        comps = channel_components(view, table, dec(split["kpis"].get("gmv")))
        comps.pop("ads_spend", None)
        return comps
    by = {str(r.get("key")): r for r in split["rows"]}
    comps = dict(components_of(view.pairs))
    comps["gmv"] = dec(split["kpis"].get("gmv"))
    comps["ads_gmv_confirmed"] = dec((by.get("ads") or {}).get("gmv"))
    daily = getattr(getattr(view, "data", None), "ads_daily", None)
    comps["ads_gmv_platform"] = (  # registry placed_ad_gmv: the placed basis, own source
        daily.gmv if daily is not None and daily.days_covered else None
    )
    aff = by.get("affiliate")
    comps["affiliate_gmv"] = Decimal(0) if aff is None else dec(aff.get("gmv"))
    return comps


#: the ads report's lines outside DVHT Sản phẩm (whose spend the campaigns carry)
OTHER_AD_LINES = ("ads_shop", "ads_livestream", "ads_other")


def ads_period_figures(
    daily: Any,
    *,
    rows: list[dict[str, Any]],
    components: dict[str, Decimal | None],
    withheld: bool,
) -> dict[str, Any]:
    """One period's ads figures from the screens' own readers: `daily` = the ads days
    (`loaders.AdsDaily`, spend and GMV of one source per day), `rows` = Tổng quan's channel
    rows (the ads lines), `components` = the window's registry components without the ads spend (net
    revenue and costs of the known orders, shop GMV, affiliate and confirmed ads GMV): the ads'
    profit is the registry's `channel_profit_ads` over them, unused when the shop profit is
    `withheld` (low cost coverage). A window with a day the ads report
    does not cover has no spend, GMV, ROAS, profit or line figure: never a partial sum."""
    from juli_backend.services.shopee_profit.ads_days import SOURCE_INCOME_TOPUP

    complete = (
        daily.window_days > 0
        and daily.days_covered == daily.window_days
        and not getattr(
            daily, "spend_unknown_days", ()
        )  # a covered day with no cost figure is not 0
        and SOURCE_INCOME_TOPUP not in daily.source_by_day.values()  # spend with no ads report
    )
    spend = daily.spend if complete else None
    gmv = daily.gmv if complete else None
    by_key = {str(r.get("key")): r.get("spend") for r in rows}
    lines: list[dict[str, Any]] = []
    if complete:
        lines = [{"key": k, "spend": by_key[k]} for k in OTHER_AD_LINES if by_key.get(k)]
    else:
        lines = [{"key": "ads_shop", "spend": None}]
    roas_ = None
    if spend is not None and gmv is not None and spend > 0:
        from juli_backend.services.analytics_agent.registry_reads import roas

        roas_ = roas(gmv, spend)
    profit = None
    if spend is not None and not withheld:
        from juli_backend.services.analytics_agent.registry_reads import channel_profit_ads

        profit = channel_profit_ads({**components, "ads_spend": spend})
    return {
        "complete": complete,
        "spend": None if spend is None else float(spend),
        "gmv": None if gmv is None else float(gmv),
        "roas": roas_,
        "profit_after_ads": None if profit is None else float(profit),
        "lines": lines,
    }


def voucher_figures_of(view: Any) -> dict[str, Any]:
    """Chat's voucher figures, read off the same `PeriodView` the tabs read (no second SQL):

    - đơn / GMV: the orders whose sale lines used a shop voucher (buyer side, `counts_in_sales`)
      and their GMV on the lines' basis (a combo counted once) -- the Phân tích voucher ranking's
      shop cell (`rankings._cell_other("vouchers")`);
    - cost: the voucher part of Ưu đãi, the seller-borne voucher C9 decided
      (`ProfitBreakdown.voucher`) on the known orders -- the ladder's `offer_voucher`
      (registry `cost_offer_voucher`), so Ưu đãi on Tổng quan holds exactly this voucher part.
      None when voucher orders exist and none of them is known (missing is never 0);
    - coverage: the voucher orders with every cost known and their share of the voucher GMV, in
      Tổng quan's words ("trên N đơn có chi phí, X % GMV");
    Per voucher there is no GMV / đơn (owner #107): `ServiceData.voucher_figures` adds the
    Connector's voucher settings (`voucher_settings_in_window`), never a result."""
    from juli_backend.services.shopee_profit.ladder import components_of
    from juli_backend.services.shopee_profit.order_profit import counts_in_sales
    from juli_backend.services.shopee_profit.shop_profit import unknown_order_ids

    pairs = list(view.pairs)
    unknown = unknown_order_ids(pairs)  # the export's rule: an unknown-status order counts too
    used = [(ln, pb) for ln, pb in pairs if ln.shop_voucher_share > 0 and counts_in_sales(ln)]
    orders = {ln.order_id for ln, _ in used}
    gmv = sum((ln.order_value for ln, _ in used), Decimal(0))
    known = [
        (ln, pb)
        for ln, pb in used
        if ln.order_id not in unknown and pb.excluded_reason is None and pb.contribution is not None
    ]
    known_orders = {ln.order_id for ln, _ in known}
    known_gmv = sum((ln.order_value for ln, _ in known), Decimal(0))
    cost = components_of(pairs)["offer_voucher"] if (known_orders or not orders) else None
    share = None if gmv <= 0 else registry_reads.cost_coverage_pct(known_gmv, gmv)
    return {
        "lines": len(pairs),
        "orders": len(orders),
        "gmv": gmv,
        "cost": cost,
        "known_orders": len(known_orders),
        # T8-7: the voucher orders in the GMV whose profit is unknown (a count, never hidden)
        "unknown_orders": len(orders & unknown),
        "known_gmv_share_pct": share,
    }


#: how far before the window a voucher's settings snapshot is looked for (the Connector reads the
#: voucher list daily; a voucher still running in the window has a snapshot near it)
SETTINGS_LOOKBACK_DAYS = 90


def voucher_settings_in_window(rows: list[Any], a: date, b: date) -> list[dict[str, Any]]:
    """The shop's vouchers that ran in [a, b], from the Connector's voucher-list snapshots
    (`platform_promotions`, promo type "voucher", order type "none": SETTINGS, not results --
    their gmv / orders are NULL). One per voucher: its newest snapshot read by `b`, else its
    first one after. Only what Shopee stated: name, run dates, the discount, the minimum spend,
    and the live usage count with the day it was read (only for a snapshot read by `b`; a
    usage count never stands in for a result of the window)."""
    by_voucher: dict[Any, list[Any]] = {}
    for r in rows:
        vid = (r.extra or {}).get("voucher_id") or (r.program_name, r.starts_at)
        by_voucher.setdefault(vid, []).append(r)
    out = []
    for snaps in by_voucher.values():
        before = [r for r in snaps if r.period_end <= b]
        r = (
            max(before, key=lambda r: (r.period_end, r.captured_at))
            if before
            else min(snaps, key=lambda r: (r.period_end, r.captured_at))
        )
        start = r.starts_at.date()
        end = r.ends_at.date() if r.ends_at is not None else None
        if start > b or (end is not None and end < a):
            continue
        extra = r.extra or {}
        usage = extra.get("current_usage") if before else None
        out.append(
            {
                "name": r.program_name,
                "starts": start,
                "ends": end,
                "discount_amount": extra.get("discount_amount"),
                "discount_percent": extra.get("discount_percent"),
                "max_value": extra.get("max_value"),
                "min_spend": extra.get("min_spend"),
                "usage": usage,
                "usage_on": r.captured_at.date() if usage is not None else None,
            }
        )
    return sorted(out, key=lambda v: (v["starts"], v["name"]))


def _own_orders(
    measured: dict[str, dict[date, Any]], stated: dict[str, dict[date, Any]], segs: set[str]
) -> Decimal | None:
    """The campaign's own orders over the window, the ONE figure the ads card's Đo lường reads:
    ``measure.load_campaign_days`` (Shopee's direct_order of the own products × (1 − the shop's
    cancel rate), one row per campaign-day), summed over the campaign's segments. None when the
    ads rows have no day of it, or a day that does not state direct_order (that function reads
    such a day as 0: missing is never 0 here)."""
    days = [d for k in segs for d in (stated.get(k) or {})]
    if not days or any(stated[k][d] is None for k in segs for d in stated.get(k) or {}):
        return None
    got = [a for k in segs for a in (measured.get(k) or {}).values()]
    return Decimal(repr(sum(float(a.orders) for a in got)))


def _idle_of(budget: dict[str, list[tuple[date, Any, Any, Any]]], segs: set[str]) -> list[Any]:
    """The campaign's under-budget days (owner #53, ``weekly.idle_days``' rule): spend under 30 %
    of that day's budget and no ad order."""
    from juli_backend.services.analytics_agent.weekly import IDLE_SPEND_SHARE

    out = []
    for k in segs:
        for day, spend, bud, orders in budget.get(k) or []:
            if bud is None or spend is None:
                continue
            if float(spend) < IDLE_SPEND_SHARE * float(bud) and not float(orders or 0):
                out.append({"day": day, "spend": float(spend), "budget": float(bud)})
    return out


def _day(raw: Any) -> date | None:
    """A date from a date / datetime / ISO text (the SQLite test world returns text)."""
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw)[:10]) if raw else None
    except ValueError:
        return None


def _campaign_may_run(change_after: Any, executed: date | None, today: date) -> bool:
    """Whether an executed new ads campaign (``ads_new_campaign``) can still be running on
    ``today``: until the seller's end, else its start (or the day it was done, if later) + days -
    1; with neither stored it never ages out."""
    try:
        after = json.loads(change_after) if isinstance(change_after, str) else change_after
    except ValueError:
        after = None
    inputs = (after or {}).get("inputs") if isinstance(after, dict) else None
    inputs = inputs if isinstance(inputs, dict) else {}
    end = _day(inputs.get("end"))
    if end is not None:
        return end >= today
    days = inputs.get("days")
    if isinstance(days, int) and not isinstance(days, bool) and days > 0:
        starts = [d for d in (_day(inputs.get("start")), executed) if d is not None]
        if starts:
            return max(starts) + timedelta(days=days - 1) >= today
    return True


#: ETL-R5: the shop reads decision_cards once every shop_proposals row has its row there
_OPEN_CARDS_MIRRORED = """select not exists (
      select 1 from shop_proposals p
       where p.shop_id = :s
         and not exists (select 1 from decision_cards d where d.id = p.id)) as mirrored"""
#: ``open_cards`` on decision_cards: the same columns and rule as the legacy read below; a hidden
#: (shadow) engine card (``meta.engine.shadow``, ``domains.decisions.reader.is_shadow``) is never
#: read (D690 / D853 (4))
_OPEN_CARDS_DECISIONS = """select kind, change_after->>'change_kind' as change_kind, item_id,
              status, planned_start, subject_label, change_after::text as change_after,
              code, updated_at,
              (updated_at > now() - interval '28 days') as recent,
              meta::text as card_meta
         from decision_cards
        where shop_id = :s and platform = 'shopee'
          and coalesce(meta->'engine'->>'shadow', 'false') <> 'true'
          and (status in ('draft','sent','changes_requested','approved','planned')
               or (status = 'executed'
                   and (updated_at > now() - interval '28 days'
                        or change_after->>'change_kind' = 'ads_new_campaign')))"""

#: ``open_cards`` on the legacy rows (a shop not mirrored yet)
_OPEN_CARDS_LEGACY = """select kind, change_after->>'change_kind' as change_kind, item_id, status,
              planned_start, subject_label, change_after::text as change_after,
              code, updated_at,
              (updated_at > now() - interval '28 days') as recent,
              (select c.metadata_json from action_cards c
                where c.id = shop_proposals.id) as card_meta
         from shop_proposals
        where shop_id = :s and platform = 'shopee'
          and (status in ('draft','sent','changes_requested','approved','planned')
               or (status = 'executed'
                   and (updated_at > now() - interval '28 days'
                        or change_after->>'change_kind' = 'ads_new_campaign')))"""


class ServiceData:
    def __init__(
        self,
        factory: SessionFactory,
        shop_id: uuid.UUID,
        platform: str = "shopee",
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._f, self.shop, self.platform = factory, shop_id, platform
        self._clock = now
        #: the shop's business id, read once (`_scope`); a 1-tuple so None is a read value
        self._business: tuple[uuid.UUID | None] | None = None
        #: the listings, read once per ask (`catalog_search` runs per word pair of a message)
        self._items_cache: dict[str, tuple[str, str | None]] | None = None

    @property
    def _tiktok(self) -> bool:
        """Read through the open API (TikTok Shop), not Seller Centre pages: no stock history,
        voucher / affiliate lines, ads rows or engine cards here (``reads_seller_centre``)."""
        return not reads_seller_centre(self.platform)

    async def ads_known(self, a: date, b: date) -> bool:
        """Is the shop's ads spend known on EVERY day of [a, b]? (NULL is not 0; a missing day
        or a day without a figure closes it.) Shopee has ads: always True."""
        if not self._tiktok:
            return True
        rows = await self._gold(("cost_ads",), gold_reads.ReadWindow(a, b))
        known = {r.day for r in rows if r.values["cost_ads"] is not None}
        return len(known) == (b - a).days + 1

    async def agent_read(
        self, kind: str, a: date, b: date, item: str | None = None
    ) -> gold_reads.AgentRead:
        """ETL-G4: one agent-table read of this shop (``gold_reads.read_agent``): typed, read-only,
        rolled back. The scope carries the shop's platform and business."""
        scope = await self._scope(Level.product if item else Level.shop, item)
        async with self._f() as s:
            try:
                return await gold_reads.read_agent(s, kind, gold_reads.ReadWindow(a, b), scope)
            finally:
                await s.rollback()

    async def _ads_closed(self, a: date, b: date) -> bool:
        return self._tiktok and not await self.ads_known(a, b)

    async def _ads_known_all(self, end: date) -> bool:
        """Every day held up to `end` has an ads figure (the raw rows carry no period)."""
        rows = await self._gold(("cost_ads",), gold_reads.ReadWindow(None, end))
        return bool(rows) and all(r.values["cost_ads"] is not None for r in rows)

    async def _scope(self, level: Level = Level.shop, item: str | None = None) -> ReadScope:
        """The read scope: this shop, its platform and business (D467: carried on every read),
        read once per ask."""
        if self._business is None:
            from juli_backend.models.platform_kernel import Shop

            async with self._f() as s:
                try:
                    business = await s.scalar(select(Shop.business_id).where(Shop.id == self.shop))
                    self._business = (business,)
                finally:
                    await s.rollback()
        return ReadScope(self.shop, Platform(self.platform), self._business[0], level, item)

    async def scope_ids(self) -> dict[str, str | None]:
        """Whose figures (D467): the platform and business every tool result carries."""
        scope = await self._scope()
        business = None if scope.business_id is None else str(scope.business_id)
        return {"platform": scope.platform.value, "business_id": business}

    async def _gold(
        self,
        ids: tuple[str, ...],
        window: gold_reads.ReadWindow,
        *,
        level: Level = Level.shop,
        item: str | None = None,
        per_entity: bool = False,
    ) -> list[gold_reads.DayValues]:
        """The typed gold read (D670): registry ids, window, scope; read-only, rolled back."""
        scope = await self._scope(level, item)
        async with self._f() as s:
            try:
                return await gold_reads.read_days(s, ids, window, scope, per_entity=per_entity)
            finally:
                await s.rollback()

    async def _q(self, sql: str, **p: Any) -> list[dict[str, Any]]:
        async with self._f() as s:
            try:
                res = await s.execute(text(sql), {"s": self.shop, **p})
                return [dict(r._mapping) for r in res]
            finally:
                await s.rollback()

    async def _svc(self, fn_name: str, **kw: Any) -> Any:
        from juli_backend.services.shopee_analytics import channel_split, metric_view, queries

        if self._tiktok:
            kw = {**kw, "platform": self.platform}
        fn = {
            "overview": queries.overview,
            "critical": queries.critical,
            "channel_split": channel_split.channel_split,
            "metric_view": metric_view.metric_view,
        }[fn_name]
        async with self._f() as s:
            try:
                return await fn(s, self.shop, **kw)
            finally:
                await s.rollback()

    async def last_complete_day(self, end: date) -> date | None:
        """The newest complete shop day on or before `end`: the one anchor query (R1, D484 Q8),
        bounded by the window end so a past window never reads a later day's freshness."""
        from juli_backend.facts.anchor import last_complete_day

        async with self._f() as s:
            try:
                return await last_complete_day(s, self.shop, as_of=end)
            finally:
                await s.rollback()

    async def shop_daily(self, end: date, item: str | None = None) -> list[dict[str, Any]]:
        if item:
            rows = await self._item_daily(end, item)
            known = not self._tiktok or await self._ads_known_all(end)
        else:
            rows = [
                {
                    "day": r.day,
                    **{key: r.values[i] for i, key in _SHOP_DAY_KEYS.items()},
                    "complete": r.complete,
                }
                for r in await self._gold(tuple(_SHOP_DAY_KEYS), gold_reads.ReadWindow(None, end))
            ]
            known = not self._tiktok or (
                bool(rows) and all(r["ads_spend"] is not None for r in rows)
            )
        if not known:  # a partial ads series would add up to a partial spend: none at all
            rows = [{**r, "ads_spend": None, "ads_gmv": None} for r in rows]
        return rows

    async def _item_daily(self, end: date, item: str) -> list[dict[str, Any]]:
        """One product's rows shaped like shop rows. A complete shop day with no product row = 0
        sales, when the product has product rows at all; a product with NO product row up to
        `end` (D10 gap 7: funnel views but no product_metrics_daily row) has unknown sales
        (NULL, never 0). views / clicks stay NULL where the product has no source rows."""
        window = gold_reads.ReadWindow(None, end)
        shop = await self._gold((), window)
        pr = {
            r.day: r.values
            for r in await self._gold(
                ("gmv", "orders", "units", "cost_ads"), window, level=Level.product, item=item
            )
        }
        tr: dict[date, dict[str, Any]] = {}
        for r in await self._gold(("views", "clicks"), window, level=Level.channel, item=item):
            t = tr.setdefault(r.day, {"views": None, "clicks": None})
            for k in ("views", "clicks"):  # a sum of the stated sources; none stated = NULL
                v = r.values[k]
                if v is not None:
                    t[k] = (t[k] or 0) + v
        zero = 0 if pr else None  # no product row at all: unknown sales, never 0
        out = []
        for r in shop:
            p_, t_ = pr.get(r.day) or {}, tr.get(r.day)
            out.append(
                {
                    "day": r.day,
                    "complete": r.complete,
                    "gmv": p_.get("gmv") or zero,
                    "orders": p_.get("orders") or zero,
                    "units": p_.get("units") or zero,
                    # a source day with no stated views keeps both NULL (as the count(views) gate)
                    "views": t_["views"] if t_ and t_["views"] is not None else None,
                    "clicks": t_["clicks"] if t_ and t_["views"] is not None else None,
                    # decision #39: the product's own ad cost (NULL = no basis, never 0)
                    "ads_spend": p_.get("cost_ads"),
                    "ads_gmv": None,
                }
            )
        return out

    async def source_daily(self, a: date, b: date, item: str | None = None) -> list[dict[str, Any]]:
        rows = await self._source_rows(a, b, item)
        if self._tiktok:  # Tab cửa hàng: its orders are not reported, and it is in no sum
            rows = [
                {**r, "orders": None, "in_total": False} if r["source"] == _TAB else r for r in rows
            ]
        return rows

    async def _source_rows(self, a: date, b: date, item: str | None) -> list[dict[str, Any]]:
        """One row per day and traffic source: of one product, or of the shop (item_id NULL)."""
        ids = ("views", "clicks", "orders", "gmv")
        rows = await self._gold(
            ids, gold_reads.ReadWindow(a, b), level=Level.channel, item=item or None
        )
        return [{"day": r.day, "source": r.entity, **r.values} for r in rows]

    async def product_daily(self, a: date, b: date) -> list[dict[str, Any]]:
        """Per product per day; SKU-only and residual rows are not products (gold_reads)."""
        rows = await self._gold(
            ("gmv", "orders", "units"),
            gold_reads.ReadWindow(a, b),
            level=Level.product,
            per_entity=True,
        )
        return [{"day": r.day, "item_id": r.entity, **r.values} for r in rows]

    async def _items(self, *, live: bool = False) -> dict[str, tuple[str, str | None]]:
        """item_id -> (name, seller_sku), through the existing `PlatformItemsRepo` read. The
        item-level row (no variation) wins; the repository scopes every read to the shop.
        `live`: without Shopee's deleted-listing placeholder (a choice never offers it; the names
        of items that sold keep it)."""
        items = await self._all_items()
        if not live:
            return items
        return {k: v for k, v in items.items() if not is_deleted_name(v[0])}

    async def _all_items(self) -> dict[str, tuple[str, str | None]]:
        if self._items_cache is not None:
            return self._items_cache
        from juli_backend.models.platform_data import ITEM_LEVEL_VARIATION
        from juli_backend.repositories.shopee_analytics import PlatformItemsRepo

        out: dict[str, tuple[str, str | None]] = {}
        async with self._f() as s:
            try:
                rows = await PlatformItemsRepo(s).all_items(self.shop)
                # copy the fields inside the session: the rollback below expires the ORM objects
                plain = [(r.item_id, r.variation_id, r.name, r.seller_sku) for r in rows]
                listed = await PlatformItemsRepo(s).listed_names(self.shop) if self._tiktok else {}
            finally:
                await s.rollback()
        for item_id, variation_id, name, sku in sorted(
            plain, key=lambda r: r[1] != ITEM_LEVEL_VARIATION
        ):
            out.setdefault(item_id, (name or item_id, sku))
        for item_id, name in listed.items():  # a TikTok shop: the `products` table's names
            out.setdefault(item_id, (name, None))
        self._items_cache = out
        return out

    async def item_names(self, ids: list[str]) -> dict[str, str]:
        if not ids:
            return {}
        items = await self._items()
        return {i: items[i][0] if i in items else i for i in ids}

    async def catalog_search(self, phrase: str) -> list[dict[str, Any]]:
        """Every word (>= 2 letters, accent- and case-insensitive) must be in the name; the exact
        item id or seller SKU also matches. At most 8, like the product Choice expects."""
        raw = phrase.strip()
        words = [_fold(w) for w in re.split(r"\s+", raw) if len(w) >= 2][:6]
        if not words:
            return []
        out = []
        for item_id, (name, sku) in (await self._items(live=True)).items():
            if (
                item_id == raw
                or (sku is not None and sku == raw)
                or all(w in _fold(name) for w in words)
            ):
                out.append({"item_id": item_id, "name": name})
        return out[:8]

    async def stock_events(self, a: date, b: date) -> list[dict[str, Any]]:
        if self._tiktok:  # no TikTok stock history: nothing is said, never "0 out of stock"
            return []
        return await self._q(
            """select item_id, read_at::date as day, min(available) as min_available,
                      string_agg(distinct listing_status, ',') as statuses
                 from stock_history where shop_id = :s
                  and read_at >= cast(:a as date) and read_at < cast(:b as date) + 1
                group by item_id, read_at::date""",
            a=a,
            b=b,
        )

    def _now_utc(self) -> datetime:
        """The clock as the screens' routes read it: naive UTC."""
        at = self._clock() if self._clock is not None else datetime.now(UTC)
        return at.astimezone(UTC).replace(tzinfo=None) if at.tzinfo else at

    async def stock_needs(self) -> list[dict[str, Any]]:
        """B2: the products' stock as Kế hoạch's "Tồn kho" block reads it: `restock.shop_needs`
        grouped by `group_products`, as `restock.to_json` (the same numbers, no second formula);
        each product and variation also carries `days_left` = runs_out_on - today (the forecast's
        own day count). TikTok has no stock history: [] (unknown, never 0)."""
        if self._tiktok:
            return []
        from juli_backend.services.stock_alert import restock
        from juli_backend.services.stock_alert import stock_basis as sb

        now = self._now_utc()
        async with self._f() as s:
            try:
                needs, _plan = await restock.shop_needs(s, self.shop, now)
            finally:
                await s.rollback()
        today = sb.local_day(now)
        products = restock.to_json(restock.group_products(needs, {}))["products"]
        for p in products:
            for x in (p, *p["skus"]):
                end = x["runs_out_on"]
                x["days_left"] = None if end is None else (date.fromisoformat(end) - today).days
        return list(products)

    async def market_price(self, item_id: str) -> dict[str, Any] | None:
        """B2: the product page's "Giá thị trường" for the Shopee product, as the seller sees it
        (`market_price.seller_view`: median, average, similar listings, unit, keyword, date, stale,
        the seller's own price). The market tables are read in `market_price`'s own `ops_role`
        block; a refusal there is `available: false` (`market_closed`), never an error. None = no
        such product / no Shopee data; TikTok has no market read."""
        if self._tiktok:
            return None
        from juli_backend.services.shopee_builder import market_price as mp
        from juli_backend.services.shopee_builder import service as builder

        async with self._f() as s:
            try:
                full = await mp.market_price(
                    s,
                    self.shop,
                    item_id,
                    variation_id=None,
                    draft_price=None,
                    as_of=None,
                    now=self._now_utc(),
                    closest=False,
                )
                return mp.seller_view(full)
            except (builder.NoShopeeData, LookupError):
                return None
            finally:
                await s.rollback()

    async def plan_month(self) -> dict[str, Any] | None:
        """Kế hoạch's month figures (`month_plan.month_plans`, the screen's own computation, the
        bars' `idle_goal=True`): for "running" and "running+draft" the month's goal (baseline +
        the cards' uplift), the month to date and the number of cards counted. None when the
        month's stored daily rows are missing (and for TikTok: no Kế hoạch)."""
        if self._tiktok:
            return None
        from juli_backend.services.shopee_analytics.stored import RowsNotMaterialized
        from juli_backend.services.shopee_recommendations import month_plan

        async with self._f() as s:
            try:
                return await month_plan.month_plans(
                    s, self.shop, now=self._now_utc(), idle_goal=True
                )
            except RowsNotMaterialized:
                return None
            finally:
                await s.rollback()

    async def open_cards(self) -> list[dict[str, Any]]:
        """Open cards (``changes_requested`` included) plus executed ones within 28 days (G4); an
        executed new ads campaign stays while it can still be running (:func:`_campaign_may_run`,
        one product, one ad campaign). `kind` is the stored (coarse) proposal kind ("ads",
        "other", ...); `change_kind` is the card's own kind id (ads_budget, ...)."""
        if self._tiktok:  # TikTok cards are not in this path (T3)
            return []
        # ETL-R5 (D708 ask 5): decision_cards once the shop is mirrored, the legacy rows before
        mirrored = await self._q(_OPEN_CARDS_MIRRORED)
        rows = await self._q(
            _OPEN_CARDS_DECISIONS if mirrored and mirrored[0]["mirrored"] else _OPEN_CARDS_LEGACY
        )
        today = datetime.now(UTC).date()
        out = []
        for r in rows:
            updated, recent = r.pop("updated_at"), r.pop("recent")
            if store.is_reverted(r.pop("card_meta")):  # E145: an undone card is not open
                continue
            if r["status"] == "executed" and not recent:
                if not _campaign_may_run(r["change_after"], _day(updated), today):
                    continue
            out.append(r)
        return out

    async def ad_lines(self, a: date, b: date) -> dict[str, dict[str, Any]] | None:
        """Tổng quan's Quảng cáo split (`channel_split` ad rows: DVHT Sản phẩm, DVHT Shop+,
        Livestream, Khác) over [a, b]: key -> {spend, gmv, orders}. None when the shop has no ads
        figure at all. A Livestream / Khác row is listed only above 0 spend, so its absence beside
        known DVHT rows is 0."""
        if self._tiktok:  # no TikTok ads read: unknown, never 0
            return None
        cs = await self._svc("channel_split", period="custom", start=a, end=b, product_id=None)
        out = {
            str(r["key"]): {"spend": r.get("spend"), "gmv": r.get("gmv"), "orders": r.get("orders")}
            for r in cs.get("rows") or []
            if str(r.get("key", "")).startswith("ads_")
        }
        if not any(v["spend"] is not None for v in out.values()):
            return None
        for key in ("ads_livestream", "ads_other"):
            out.setdefault(key, {"spend": 0, "gmv": 0, "orders": 0})
        return out

    async def overview(self, a: date, b: date) -> dict[str, Any]:
        body = dict(await self._svc("overview", period="custom", start=a, end=b))
        return _null_profit(body, "overview") if await self._ads_closed(a, b) else body

    async def metric_view(self, metric: str, a: date, b: date, item: str | None) -> dict[str, Any]:
        body = dict(
            await self._svc(
                "metric_view", metric=metric, period="custom", start=a, end=b, product_id=item
            )
        )
        if metric == "margin" and await self._ads_closed(a, b):
            return _null_margin_cells(body)
        return body

    async def critical(self, a: date, b: date) -> dict[str, Any]:
        body = dict(await self._svc("critical", period="custom", start=a, end=b))
        return _null_profit(body, "critical") if await self._ads_closed(a, b) else body

    @staticmethod
    def _lines(kpis: dict[str, Any] | None, net_revenue: Any) -> dict[str, Any]:
        k = kpis or {}
        return {
            "net_revenue": net_revenue,
            "cost_ads": k.get("cost_ads"),
            "cost_affiliate": k.get("cost_affiliate"),
            "cost_offers": k.get("cost_offers"),
            "margin_gross_pct": k.get("margin_gross_pct"),
            "margin_contribution_pct": k.get("margin_contribution_pct"),
        }

    async def _net_revenue(self, a: date, b: date, item: str | None) -> Any:
        if item is not None:
            return None
        return ((await self.overview(a, b)).get("shop_profit") or {}).get("net_revenue")

    async def cost_lines(self, a: date, b: date, item: str | None = None) -> dict[str, Any]:
        """Ads / affiliate / offers from the channel split's KPIs; net revenue from overview
        shop_profit. No new formula: every figure is the analytics service's own."""
        if await self._ads_closed(a, b):  # total cost needs the ads spend: unknown, never 0
            return self._lines(None, None)
        cs = await self._svc("channel_split", period="custom", start=a, end=b, product_id=item)
        return self._lines(cs.get("kpis"), await self._net_revenue(a, b, item))

    async def cost_lines_pair(
        self, a1: date, b1: date, a0: date, b0: date, item: str | None = None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Two windows of one scope in one read. The channel split also answers the window before
        it (`kpis_prev`, same length, the days before), so adjacent equal windows need ONE call
        instead of two (the cost chain read every top product twice)."""
        if await self._ads_closed(a1, b1) or await self._ads_closed(a0, b0):
            return await self.cost_lines(a1, b1, item), await self.cost_lines(a0, b0, item)
        n = (b1 - a1).days + 1
        adjacent = b0 == a1 - timedelta(days=1) and (b0 - a0).days + 1 == n
        cs = await self._svc("channel_split", period="custom", start=a1, end=b1, product_id=item)
        now = self._lines(cs.get("kpis"), await self._net_revenue(a1, b1, item))
        if adjacent and cs.get("kpis_prev") is not None:
            before = self._lines(cs.get("kpis_prev"), await self._net_revenue(a0, b0, item))
        else:
            before = await self.cost_lines(a0, b0, item)
        return now, before

    # ------------------------------------------------------------------ entities (Track J)

    #: the one entity `entity_totals` answers since D674 (voucher / no_voucher / all removed:
    #: no live caller, and gold has no split by voucher use)
    ENTITY_KINDS = ("affiliate",)

    #: The product line basis (registry / `shopee_analytics.engine`): a confirmed line has a
    #: payment time and a quantity, and counts unless its status is a refund status
    #: (`counts_in_sales`) or it was cancelled (owner #99); the day is the line's order day.
    @staticmethod
    def _sales_basis(product: bool = False) -> str:
        from juli_backend.facts.order_status import REFUND_STATUSES, OrderStatus

        refunds = ", ".join(f"'{x.value}'" for x in sorted(REFUND_STATUSES, key=lambda x: x.value))
        # owner #99: a PRODUCT's sales leave out cancelled lines; the shop-level line basis keeps
        # them, as the headline does
        if product:
            refunds += f", '{OrderStatus.CANCELLED.value}'"
        return f"paid_at is not null and qty > 0 and status not in ({refunds})"

    async def entity_totals(
        self, kind: str, a: date, b: date, item: str | None = None
    ) -> dict[str, Any]:
        """Affiliate đơn, GMV and commission over [a, b] (D674: the only kind). The shop: đơn /
        GMV of the Tổng quan TTLK row (`channel_split`: the flagged order lines, D696 rule 9; the
        traffic report is funnel-only) and the commission from gold (`cost_affiliate`, the
        settlement deduction the dashboard shows, D670 / D695). One product: its affiliate lines
        (`product_affiliate_from_lines`, D677)."""
        if kind not in self.ENTITY_KINDS:
            raise ValueError(f"entity kind {kind!r} is not read (D674)")
        if self._tiktok:  # no affiliate source: one explicit unknown
            return dict(UNKNOWN_ENTITY)
        if item is not None:
            return await self.product_affiliate_from_lines(a, b, item)
        scope = await self._scope()
        async with self._f() as s:
            try:
                got = await gold_reads.read_window(
                    s, ("cost_affiliate",), gold_reads.ReadWindow(a, b), scope
                )
            finally:
                await s.rollback()
        gmv, orders = await self.affiliate_figures(a, b)
        return {"orders": orders, "gmv": gmv, "cost": got["cost_affiliate"].value}

    async def affiliate_figures(self, a: date, b: date) -> tuple[Any, Any]:
        """TTLK (GMV, đơn) over [a, b]: the stored channel days the funnel's TTLK row reads
        (`channel_split.channel_figures`, D696 rule 9), without building the whole channel-split
        payload (G-SPEED); the row itself only when no day of the window is stored."""
        from juli_backend.services.shopee_analytics.channel_split import load_channel_window

        async with self._f() as s:
            try:
                cells = await load_channel_window(s, self.shop, a, b)
            finally:
                await s.rollback()
        if cells is not None:
            return cells.gmv.get("affiliate"), cells.orders.get("affiliate")
        row = await self.affiliate_row(a, b)
        return (None, None) if row is None else (row.get("gmv"), row.get("orders"))

    async def affiliate_row(self, a: date, b: date) -> dict[str, Any] | None:
        """The Tổng quan TTLK row over [a, b] (đơn / GMV of the flagged lines, the screen's own);
        None when the shop has no Shopee window for it (missing is never 0)."""
        from juli_backend.services.shopee_analytics import NoShopeeData, RowsNotMaterialized

        try:
            cs = await self._svc("channel_split", period="custom", start=a, end=b)
        except (NoShopeeData, RowsNotMaterialized):
            return None
        return next((r for r in cs.get("rows") or [] if r.get("key") == "affiliate"), None)

    async def product_affiliate_from_lines(self, a: date, b: date, item: str) -> dict[str, Any]:
        """ONE product's affiliate đơn, GMV (deal price x qty) and commission over [a, b], from
        its affiliate order lines and `affiliate_lines` (D677, R4 allowlist row): product gold has
        no affiliate figures yet; the commission moves to gold when w4-engine-2 ETL-B8 fills it.
        Product line basis (`_sales_basis(product=True)`); a missing commission is None."""
        row = (
            await self._q(
                f"""select count(distinct order_ref) as orders,
                           coalesce(sum(deal_price * qty), 0) as gmv
                      from order_lines
                     where shop_id = :s and platform = 'shopee' and day between :a and :b
                       and {self._sales_basis(True)} and affiliate
                       and item_id = :i""",  # nosec B608 — the basis is a fixed literal
                a=a,
                b=b,
                i=item,
            )
        )[0]
        comm = await self._q(
            """select sum(commission) as c from affiliate_lines
                where shop_id = :s and platform = 'shopee' and day between :a and :b
                  and coalesce(valid, true) and item_id = :i""",
            a=a,
            b=b,
            i=item,
        )
        return {"orders": row["orders"], "gmv": row["gmv"], "cost": comm[0]["c"]}

    async def voucher_figures(self, a: date, b: date) -> dict[str, Any] | None:
        """The window's voucher figures from the screens' own view (`voucher_figures_of`); None
        when the shop has no Shopee window at all (and for TikTok: no source)."""
        if self._tiktok:
            return None
        async with self._f() as s:
            try:
                env = await self._reco_env(s, a, b)
                if env is None:
                    return None
                out = voucher_figures_of(env.view)
                out["settings"] = await self._voucher_settings(s, a, b)
                return out
            finally:
                await s.rollback()

    async def programme_costs(self, a: date, b: date) -> dict[str, Any] | None:
        """The Combo part of Ưu đãi over [a, b], the ladder's `offer_combo` (registry
        `cost_offer_combo`) of the same `PeriodView` the Ưu đãi screen reads (no second formula);
        `offer_promo` is ONE figure for Deal sốc + Flash Sale + shop programmes and is not read.
        None when the shop has no Shopee window at all (and for TikTok: no source)."""
        if self._tiktok:
            return None
        from juli_backend.services.shopee_profit.ladder import components_of

        async with self._f() as s:
            try:
                env = await self._reco_env(s, a, b)
                if env is None:
                    return None
                parts = components_of(env.view.pairs)
                return {
                    "lines": len(list(env.view.pairs)),
                    "combo": parts["offer_combo"],
                }
            finally:
                await s.rollback()

    async def _voucher_settings(self, s: AsyncSession, a: date, b: date) -> list[dict[str, Any]]:
        from juli_backend.models.ingest import ORDER_TYPE_NONE
        from juli_backend.repositories.shopee_analytics import PlatformPromotionsRepo

        rows = await PlatformPromotionsRepo(s).overlapping(
            self.shop,
            promo_types=["voucher"],
            start=a - timedelta(days=SETTINGS_LOOKBACK_DAYS),
            end=b + timedelta(days=SETTINGS_LOOKBACK_DAYS),
            order_types=[ORDER_TYPE_NONE],
        )
        return voucher_settings_in_window(rows, a, b)

    async def _reco_env(self, s: AsyncSession, a: date, b: date) -> Any:
        from dataclasses import replace

        from juli_backend.services.shopee_analytics import channel_split, loaders, service
        from juli_backend.services.shopee_recommendations.env import RecoEnv

        window = await service.resolve(
            s, self.shop, period="custom", start=a, end=b, to_anchor=True
        )
        if window is None:
            return None
        ctx = await loaders.load_context(s, self.shop)
        ctx = replace(ctx, rules=ctx.rules.for_month(f"{window.end:%Y-%m}"))
        view = await service.load_view(s, self.shop, ctx, window, funnel=True, rows="soft")
        cells = await channel_split.load_channel_window(s, self.shop, window.start, window.end)
        # D828: the env ends where the resolved window does (a custom range stops at the anchor)
        return RecoEnv(ctx=ctx, view=view, as_of=window.end, channel_cells=cells)

    async def product_profit(self, item: str, a: date, b: date) -> dict[str, Any] | None:
        if await self._ads_closed(a, b):
            return {
                "profit": None,
                "margin_pct": None,
                "coverage_pct": None,
                "gmv": None,
                "contribution_before_ads": None,
                "break_even_roas": None,
                "reason_code": REASON_ADS_SCOPE_MISSING,
            }
        from juli_backend.services.shopee_profit.shop_profit import (
            product_margin_pct_shown,
            product_profit_shown,
        )

        async with self._f() as s:
            try:
                env = await self._reco_env(s, a, b)
                p = None if env is None else env.product(item)
                if p is None:
                    return None
                return {
                    "profit": product_profit_shown(p),
                    "margin_pct": product_margin_pct_shown(p),
                    "coverage_pct": p.cost_coverage_pct,
                    "gmv": p.gmv,
                    "ad_spend": p.ad_spend if env.view.ads.known_spend is not None else None,
                    "hidden_reason": hidden_reason(p),
                    **_product_break_even(p),
                }
            finally:
                await s.rollback()

    async def product_profit_rows(self, a: date, b: date) -> list[dict[str, Any]]:
        """Every product's profit after ads, contribution before ads and ROAS hoà vốn: the
        shared `ProductProfit` rows the cards and Phân tích read (`RecoEnv.product`)."""
        if await self._ads_closed(a, b):
            return []
        from juli_backend.services.shopee_profit.shop_profit import (
            product_margin_pct_shown,
            product_profit_shown,
        )

        async with self._f() as s:
            try:
                env = await self._reco_env(s, a, b)
                if env is None:
                    return []
                return [
                    {
                        "item_id": item,
                        "name": env.name(item),
                        "profit": product_profit_shown(p),
                        "ad_spend": p.ad_spend if env.view.ads.known_spend is not None else None,
                        "margin_pct": product_margin_pct_shown(p),
                        "gmv": p.gmv,
                        "hidden_reason": hidden_reason(p),
                        **_product_break_even(p),
                    }
                    for item, p in env.view.profit.products.items()
                ]
            finally:
                await s.rollback()

    async def ads_period(self, a: date, b: date) -> dict[str, Any] | None:
        """The whole ads over [a, b] (`ads_period_figures`): the ads days and ads lines of the
        screens' view and the registry components of that window (the ads' profit is the
        registry's `channel_profit_ads`). None when the shop has no Shopee window."""
        if self._tiktok:  # no TikTok ads read
            return None
        from juli_backend.services.shopee_analytics import channel_split
        from juli_backend.services.shopee_analytics.shared import shop_profit_of

        async with self._f() as s:
            try:
                env = await self._reco_env(s, a, b)
                if env is None:
                    return None
                view = env.view
                split = await channel_split.split_figures(s, self.shop, view, view.window)
                return ads_period_figures(
                    view.data.ads_daily,
                    rows=split["rows"],
                    components=_ads_components(view, split),
                    withheld=shop_profit_of(view).withheld,
                )
            finally:
                await s.rollback()

    async def campaign_rows(self, a: date, b: date) -> list[dict[str, Any]]:
        """Per ad campaign from the ads report (the analytics view): spend, direct GMV, profit
        before ads read by `shopee_recommendations.evaluate.campaign_profile`; ROAS and ROAS hoà
        vốn come from the metric registry. One row per campaign (`merge_campaigns`)."""
        if self._tiktok:
            return []
        from decimal import Decimal

        from juli_backend.services.shopee_analytics.fmt import ratio
        from juli_backend.services.shopee_analytics.shared import shop_profit_of
        from juli_backend.services.shopee_builder.engine_families import integrate
        from juli_backend.services.shopee_recommendations.evaluate import campaign_profile

        raw: list[dict[str, Any]] = []
        async with self._f() as s:
            try:
                env = await self._reco_env(s, a, b)
                if env is None:
                    return []
                days = Decimal(env.window_days)
                own = await self._campaign_days(s, a, b)
                hist = {h.key: h for h in integrate.ads_history(env)}
                known_vi = shop_profit_of(env.view).label
                for c in env.view.ads.campaigns:
                    prof = campaign_profile(env, c.key)
                    if prof is None:
                        continue
                    segs = {c.key, *getattr(c, "report_keys", ())}
                    ppo = integrate.campaign_profit_per_order(env, c.key, hist.get(c.key))
                    raw.append(
                        {
                            "key": c.key,
                            "name": c.name or c.key,
                            "items": dict(c.products or {}),
                            "spend": c.spend,
                            "gmv": prof["direct_per_day"] * days if prof["direct_known"] else None,
                            # NULL is not 0: no rate = unknown, but a segment with no direct GMV
                            # contributes 0 before ads (it only spent)
                            "before_ads": prof["profit_before_ads_per_day"] * days
                            if prof["rate"] is not None and prof["direct_known"]
                            else None
                            if not prof["direct_known"]
                            else (Decimal(0) if prof["direct_per_day"] <= 0 else None),
                            "own_orders": _own_orders(own["measured"], own["days"], segs),
                            "gmv_all": c.gmv,
                            "profit_per_order": ppo,
                            "running": c.running,
                            "under_budget_days": _idle_of(own["budget"], segs),
                            "known_cost_vi": known_vi,
                        }
                    )
                shop_be = ratio(env.view.profit.break_even_roas, 2)
            finally:
                await s.rollback()
        return apply_shop_break_even(merge_campaigns(raw), shop_be)

    async def _campaign_days(self, s: AsyncSession, a: date, b: date) -> dict[str, Any]:
        """Per campaign segment, from the Connector's ads rows (``ads_campaign_daily``): whether
        each day states Shopee's ``direct_order`` (one row per campaign-day, the placed-orders
        row first, as ``measure.campaign_days_of``), its (day, spend, budget, ad orders) rows,
        and the days of ``measure.load_campaign_days`` (the own orders' one basis)."""
        from juli_backend.repositories import PlatformDailyMetricsRepo
        from juli_backend.services.shopee_analytics import loaders
        from juli_backend.services.shopee_recommendations.loader import ADS_DAILY

        rows = await PlatformDailyMetricsRepo(s).window(
            self.shop, datasets=[ADS_DAILY], start=a, end=b, any_item=True
        )
        chosen: dict[tuple[str, date], Any] = {}
        for r in rows:
            if r.segment == "all":
                continue
            key = (r.segment, r.day)
            if key not in chosen or r.order_type == loaders.PLACED:
                chosen[key] = r
        days: dict[str, dict[date, Any]] = {}
        budget: dict[str, list[tuple[date, Any, Any, Any]]] = {}
        for (seg, day), r in chosen.items():
            extra = dict(r.extra or {})
            days.setdefault(seg, {})[day] = extra.get("direct_order")
            budget.setdefault(seg, []).append(
                (day, extra.get("cost"), extra.get("daily_budget"), r.orders)
            )
        from juli_backend.services.shopee_recommendations.measure import load_campaign_days

        measured = await load_campaign_days(s, self.shop, a, b)
        return {"days": days, "budget": budget, "measured": measured}

    async def budget_days(self, a: date, b: date) -> list[dict[str, Any]]:
        """Per day: the shop's ad spend, its ad orders and its summed daily budget (None when a
        campaign has no budget limit that day). The ads report rows `ads_campaign_daily`, read
        through the existing `PlatformDailyMetricsRepo`."""
        if self._tiktok:
            return []
        from decimal import Decimal

        from juli_backend.repositories import PlatformDailyMetricsRepo
        from juli_backend.services.shopee_recommendations.loader import ADS_DAILY

        async with self._f() as s:
            try:
                rows = await PlatformDailyMetricsRepo(s).window(
                    self.shop, datasets=[ADS_DAILY], start=a, end=b, any_item=True
                )
                plain = [(r.day, r.segment, dict(r.extra or {}), r.orders) for r in rows]
                # the same reconcile as Đo lường / the dashboard: the day's spend is the ONE total
                from juli_backend.services.shopee_analytics import loaders
                from juli_backend.services.shopee_recommendations.measure import reconciled_spend

                raw: dict[tuple[str, date], Decimal] = {}
                classes: dict[tuple[str, date], str] = {}
                for day, seg, extra, _o in plain:
                    if seg != "all":
                        raw[(seg, day)] = raw.get((seg, day), Decimal(0)) + Decimal(
                            str(extra.get("cost") or 0)
                        )
                        classes[(seg, day)] = loaders.ad_type_class(extra.get("ad_type"))
                fixed = await reconciled_spend(s, self.shop, raw, classes, a, b)
            finally:
                await s.rollback()
        per: dict[date, dict[str, Any]] = {}
        for day, seg, extra, orders in plain:
            if seg == "all":
                continue
            d = per.setdefault(
                day, {"day": day, "spend": Decimal(0), "budget": Decimal(0), "ad_orders": 0.0}
            )
            d["ad_orders"] += float(orders or 0)
            bud = extra.get("daily_budget")
            d["budget"] = (
                None if bud is None or d["budget"] is None else d["budget"] + Decimal(str(bud))
            )
        for (_seg, day), value in fixed.items():  # a day with no campaign row has no row here
            if day in per:
                per[day]["spend"] += value
        return [per[k] for k in sorted(per)]
