"""Load a :class:`RecoEnv` for one shop inside its tenant scope.

Reads go through the analytics loaders (one view of the history window, the same numbers the
screens show) and a few extra repositories for the live ads / voucher settings. The caller
holds the shop scope (``with_shop_scope`` / ``get_active_shop``).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.facts.anchor import default_as_of
from juli_backend.repositories import PlatformDailyMetricsRepo, PlatformPromotionsRepo
from juli_backend.services import shop_rules
from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.shopee_analytics import (
    channel_split,
    forecast_base,
    funnel,
    kol,
    loaders,
    service,
)
from juli_backend.services.shopee_analytics.windows import Window
from juli_backend.services.shopee_builder.engine.contract import StaleMarker
from juli_backend.services.shopee_recommendations import config, current, store
from juli_backend.services.shopee_recommendations.env import (
    CampaignSetting,
    RecoEnv,
    SkuFloorPrice,
    TargetDay,
    VoucherSetting,
)
from juli_backend.services.shopee_recommendations.listing import Keyword, Listing
from juli_backend.services.stock_alert import cards as stock_cards

FUNNEL_HISTORY_DAYS = 60

ADS_DAILY = "ads_campaign_daily"


def _d(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except (ArithmeticError, ValueError):  # an unreadable setting is "not known"
        return None


#: F6 / fault 3: a campaign day read at most this many days after it carries its own settings.
TARGET_READ_LAG_DAYS = 1
#: Shopee's days are GMT+7.
_VN = timezone(timedelta(hours=7))


def target_reliable(day: date, captured_at: datetime | None) -> bool:
    """The Connector stores the campaign's settings as it sees them at READ time: a row read on
    its own day or the next (GMT+7) holds that day's ROAS target; a later read does not."""
    if captured_at is None:
        return False
    read = (captured_at if captured_at.tzinfo else captured_at.replace(tzinfo=UTC)).astimezone(_VN)
    return 0 <= (read.date() - day).days <= TARGET_READ_LAG_DAYS


async def load_campaign_settings(
    session: AsyncSession, shop_id: uuid.UUID, ctx: loaders.ShopContext, window: Window
) -> dict[str, CampaignSetting]:
    rows = await PlatformDailyMetricsRepo(session).window(
        shop_id, datasets=[ADS_DAILY], start=window.start, end=window.end, any_item=True
    )
    latest: dict[str, Any] = {}
    changes: dict[str, int] = {}
    previous: dict[str, Decimal | None] = {}
    per_day: dict[str, dict[Any, tuple[Decimal, Decimal | None]]] = {}
    history: dict[str, dict[Any, TargetDay]] = {}
    newest_target: dict[str, Decimal] = {}
    target_key: dict[str, bool] = {}  # the latest row says its target (null = system-set)
    week_start = window.end - timedelta(days=6)
    for r in sorted(rows, key=lambda r: (r.day, r.captured_at)):
        if r.segment != "all":
            latest[r.segment] = r
            extra = r.extra or {}
            per_day.setdefault(r.segment, {})[r.day] = (
                _d(extra.get("cost")) or Decimal(0),
                _d(extra.get("daily_budget")),
            )
            target = _d(extra.get("roi_two_target"))
            if "roi_two_target" in extra:
                target_key[r.segment] = True
            else:
                target_key.pop(r.segment, None)
            if target is not None:
                newest_target[r.segment] = target
            # F6 / fault 3: a placed-orders row read on the day or the day after holds that
            # day's own target; a later read (a backfill) holds the target of the read day
            if r.order_type in (None, loaders.PLACED) or r.day not in history.get(r.segment, {}):
                history.setdefault(r.segment, {})[r.day] = (
                    _d(extra.get("cost")) or Decimal(0),
                    _d(extra.get("daily_budget")),
                    target,
                    _d(extra.get("direct_gmv")),  # owner #121: the campaign's own products
                    target_reliable(r.day, r.captured_at),
                )
            roas = _d((r.extra or {}).get("roi_two_target"))
            if r.segment in previous and previous[r.segment] != roas and r.day >= week_start:
                changes[r.segment] = changes.get(r.segment, 0) + 1
            previous[r.segment] = roas
    out: dict[str, CampaignSetting] = {}
    for seg, r in latest.items():
        extra = r.extra or {}
        name = r.platform_source or seg
        setting = CampaignSetting(
            key=seg,
            name=name,
            daily_budget=_d(extra.get("daily_budget")),
            # fault 4: the newest day that says the target (a row without it is not "none")
            roas_target=_d(extra.get("roi_two_target"))
            if target_key.get(seg)
            else newest_target.get(seg),
            purpose=ctx.purposes.get(seg) or ctx.purposes.get(name),
            campaign_id=None if extra.get("campaign_id") is None else str(extra["campaign_id"]),
            roas_changes_7d=changes.get(seg, 0),
            days=tuple(v for _, v in sorted(per_day.get(seg, {}).items())),
            history=tuple(v for _, v in sorted(history.get(seg, {}).items())),
        )
        out[seg] = setting
        out[name] = setting
    return out


async def load_voucher_settings(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> list[VoucherSetting]:
    rows = await PlatformPromotionsRepo(session).overlapping(
        shop_id,
        promo_types=["voucher"],
        start=window.start - timedelta(days=60),
        end=window.end,
    )
    newest: dict[str, Any] = {}
    for r in rows:
        extra = r.extra or {}
        vid = extra.get("voucher_id")
        if vid is None:
            continue
        key = str(vid)
        if key not in newest or r.captured_at >= newest[key].captured_at:
            newest[key] = r
    out = []
    for vid, r in sorted(newest.items()):
        e = r.extra or {}
        out.append(
            VoucherSetting(
                voucher_id=vid,
                name=r.program_name,
                value=_d(e.get("discount_amount")),
                pct=_d(e.get("discount_percent")),
                max_value=_d(e.get("max_value")),
                min_spend=_d(e.get("min_spend")),
                usage_limit=None if e.get("usage_limit") is None else int(e["usage_limit"]),
                starts_at=r.starts_at.isoformat() if r.starts_at else None,
                ends_at=r.ends_at.isoformat() if r.ends_at else None,
            )
        )
    return out


def listing_from(src: loaders.ListingSource, env: RecoEnv) -> Listing:
    """The audited listing of one product: the snapshot's title / cover / price (the catalogue
    and the newest order line stand in when there is no snapshot) and its keyword key list."""
    head = src.header
    title = (head.title if head and head.title else None) or env.ctx.catalog.name(src.item_id)
    price = head.current_price if head and head.current_price else None
    if price is None:
        prices = [p for sku in env.skus_of(src.item_id) if (p := env.current_price(sku))]
        price = min(prices) if prices else None
    images = list(head.image_urls) if head else []
    keywords = []
    for seed in src.seeds:
        m = src.market.get(seed.keyword)
        keywords.append(
            Keyword(
                seed.keyword,
                seed.role,
                None if m is None or m.volume is None else int(m.volume),
                None if m is None or m.difficulty is None else float(m.difficulty),
            )
        )
    return Listing(
        item_id=src.item_id,
        title=title,
        cover_url=images[0] if images else None,
        image_count=len(images),
        price=price,
        keywords=tuple(sorted(keywords, key=lambda k: (k.role, k.keyword))),
    )


def forecast_stale(env: RecoEnv) -> StaleMarker | None:
    """F5b (owner #288): the one old-data rule the builder and Chat use -- the newest order day
    more than ``forecast_base.STALE_GRACE_DAYS`` days before ``env.today`` (traffic: one more
    day of expected lag). Load ``env`` with the real clock as ``now``: an ``env`` loaded without
    it takes ``as_of`` as its today. The sentence: ``shopee_builder.reasons.stale_reason``."""
    rows = current.rows_of(env)
    if rows is None:
        return None
    return forecast_base.stale_marker(forecast_base.last_days(rows), env.today)


async def load_floor_env(
    session: AsyncSession, shop_id: uuid.UUID, *, as_of: date | None = None
) -> RecoEnv | None:
    """The base of every env: the shop context and the history window's analytics view as of
    ``as_of`` (default: the newest day the shop has data for); None when the shop has no Shopee
    numbers. :func:`load_env` builds on it; the floor rule (``RecoEnv.floors``) reads only it."""
    anchor = as_of or await default_as_of(session, shop_id)
    if anchor is None:
        return None
    window = Window(anchor - timedelta(days=config.HISTORY_DAYS - 1), anchor)
    ctx = await loaders.load_context(session, shop_id)
    # P98 / ADR-122 d.2: the cards and the builder read the stored funnel, as the screens do
    view = await service.load_view(session, shop_id, ctx, window, funnel=True)
    cells = await channel_split.load_channel_window(session, shop_id, window.start, window.end)
    return RecoEnv(ctx=ctx, view=view, as_of=anchor, channel_cells=cells)


async def floor_prices(
    session: AsyncSession, shop_id: uuid.UUID, *, as_of: date, since: date
) -> dict[str, tuple[SkuFloorPrice, ...]]:
    """ETL-B3 (D688 2): per product, each SKU's price after discounts, floor price and units sold
    since ``since``, from the env :func:`load_env` builds on (one floor rule). Empty when the shop
    has no Shopee numbers."""
    env = await load_floor_env(session, shop_id, as_of=as_of)
    return {} if env is None else env.floor_prices(since)


async def load_env(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    as_of: date | None = None,
    now: Any = None,
) -> RecoEnv | None:
    """The environment for ``as_of`` (default: the newest day the shop has data for); None when
    the shop has no Shopee numbers."""
    env = await load_floor_env(session, shop_id, as_of=as_of)
    if env is None:
        return None
    anchor, window, ctx, view = env.as_of, env.view.window, env.ctx, env.view
    # F2: 60 days of stored funnel rows for the builder's adaptive base window
    env.funnel_history = await funnel.load_rows(
        session, shop_id, Window(anchor - timedelta(days=FUNNEL_HISTORY_DAYS - 1), anchor)
    )
    # F2 staleness is judged against the clock; an explicit as_of (a past date, a test) is its
    # own "today", so a forecast read as of a past day is not stale by construction
    env.today = lifecycle.vn_day(now) if now is not None else (as_of or lifecycle.vn_today())
    env.campaigns = await load_campaign_settings(session, shop_id, ctx, window)
    env.cancel_rate = await loaders.load_cancel_rate(session, shop_id, window)
    env.vouchers = await load_voucher_settings(session, shop_id, window)
    # Q1 / Q2 / D404: no card holds its product any more (env.locked stays empty)
    env.stock_stopped, _ = await stock_cards.load_stopped(session, shop_id, ctx.catalog)
    env.calibration = await store.load_calibrations(session, shop_id)
    env.pooled_calibration = await store.load_pooled_calibrations(session)
    env.acceptance = await store.load_acceptance(session, shop_id)
    env.sim = await store.load_sim(session, shop_id)
    env.banned_terms = tuple(await shop_rules.banned_terms(session, shop_id))
    env.kol = (await kol.load_model(session, shop_id, ctx, view)).pool
    # every active listing, sold or not: hide / relist / title of a listing nobody bought lately
    wanted = [
        *env.listing_item_ids(),
        *(i for i in env.view.active_items if i not in env.excluded),
    ]
    sources = await loaders.load_listing_sources(session, shop_id, list(dict.fromkeys(wanted)))
    env.listings = {item: listing_from(src, env) for item, src in sources.items()}
    return env
