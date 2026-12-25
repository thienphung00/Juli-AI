"""The sample shop's load: ensure the shop, replace its generated data, ingest, materialize.

Moved here from ``scripts/sample_shop/loader.py`` (b5) so the worker's nightly reload
(``reload.py``, ``juli_backend.sample_shop_reload``) and the operator CLI
(``python -m scripts.sample_shop``, which keeps its arguments and calls :func:`load`) run the same
code. :func:`load` runs the same ``services.ingest.ingest`` a Connector's POST reaches (consent,
validation, writers), then ``materialize.backfill_shop``. Safety, all refusals raised as
:class:`SampleShopRefused` before anything is written:

- the loader writes only a shop IT created: platform shopee, ``shopee_shop_id`` inside the
  reserved synthetic range (``catalog.SAMPLE_SHOPEE_SHOP_ID_MIN..MAX``) and no credential
  (TikTok credential, Shopee grant, ingest token, production-write row);
- Client shop A and the Juli sandbox shop ids are refused by name;
- an end date after today (GMT+7) is refused.

Re-running is idempotent: the shop is found by its reserved id, every write is an upsert, and the
generated data of the old window is replaced first (``replace``: ``reset.replace_generated`` on
the operator's owner connection; the worker passes the owner function of migration 150).
No LLM, no network.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from juli_backend.services.ingest import events
from juli_backend.services.metrics import Platform
from juli_backend.services.sample_shop import decisions, reset
from juli_backend.services.sample_shop.catalog import (
    SAMPLE_SHOP_NAME,
    SAMPLE_SHOPEE_SHOP_ID,
    SAMPLE_SHOPEE_SHOP_ID_MAX,
    SAMPLE_SHOPEE_SHOP_ID_MIN,
)
from juli_backend.services.sample_shop.generator import Post, SampleShop

if TYPE_CHECKING:
    from sqlalchemy import Select

    from juli_backend.database import Shop
    from juli_backend.models.ingest import IngestDatasetStatus

#: Client shop A (a client's real shop) and Juli's TikTok sandbox shop: never written,
#: whatever else holds.
FORBIDDEN_SHOP_IDS = frozenset(
    {
        uuid.UUID("2b1da87b-d0a8-46a6-b3c6-2132be0b5f4f"),
        uuid.UUID("1862f13b-de2c-4fae-a4ad-70298cead913"),
    }
)
COST_REASON = "Dữ liệu mẫu: giá vốn tổng hợp"
#: P100 S2-D2: ``service`` for the data, ``llm_processing`` so the one live AI title draft per
#: product (S2-D) passes the LLM gate. Synthetic data only; granted by the Juli operator.
SAMPLE_CONSENT_SCOPES: tuple[str, ...] = ("service", "llm_processing")
#: ``shops.kind`` of the sample shop (migration 130's CHECK: real / sandbox / sample).
SAMPLE_SHOP_KIND = "sample"
#: The marker a load writes as its LAST step (``ingest_dataset_status``, platform ``shopee``,
#: this dataset name; ``last_period_end`` = the window's end). The table is generated data, so
#: the next load's delete removes it first: a load that stops midway leaves no marker and the
#: nightly reload runs again. No Connector dataset has this name, so Ops never lists it.
LOADED_MARKER = "sample_shop_loaded"


class SampleShopRefused(Exception):
    """A safety rule stopped the load; nothing was written."""


def in_reserved_range(shopee_shop_id: str | None) -> bool:
    return (
        shopee_shop_id is not None
        and shopee_shop_id.isdigit()
        and SAMPLE_SHOPEE_SHOP_ID_MIN <= int(shopee_shop_id) <= SAMPLE_SHOPEE_SHOP_ID_MAX
    )


def check_target(
    shop_id: uuid.UUID | None,
    *,
    platform: str,
    shopee_shop_id: str | None,
    has_credentials: bool,
    has_connector_data: bool = False,
) -> None:
    """Refuse any existing shop this loader did not create.

    ``has_connector_data``: the shop holds a payload a Connector posted (``token_id`` set; the
    loader posts NULL). Before migration 152 ``juli_app`` could UPDATE ``shops``, so a real shop
    could have been retagged ``kind = 'sample'`` with a reserved id; its own data gives it away."""
    if shop_id in FORBIDDEN_SHOP_IDS:
        raise SampleShopRefused(f"shop {shop_id} is never written by the sample loader")
    if platform != Platform.shopee:
        raise SampleShopRefused("target shop is not a Shopee shop")
    if not in_reserved_range(shopee_shop_id):
        raise SampleShopRefused(
            f"shopee_shop_id {shopee_shop_id!r} is outside the reserved sample range "
            f"{SAMPLE_SHOPEE_SHOP_ID_MIN}..{SAMPLE_SHOPEE_SHOP_ID_MAX}: not a sample shop"
        )
    if has_credentials:
        raise SampleShopRefused("target shop holds a credential: not a sample shop")
    if has_connector_data:
        raise SampleShopRefused("target shop holds Connector data: not a sample shop")


def check_new_shopee_id(shopee_shop_id: str) -> None:
    if not in_reserved_range(shopee_shop_id):
        raise SampleShopRefused(f"shopee shop id {shopee_shop_id} is outside the reserved range")


async def _has_credentials(session: AsyncSession, shop_id: uuid.UUID) -> bool:
    from juli_backend.models.ingest import IngestToken
    from juli_backend.models.models import ProductionWriteShop, TikTokCredential
    from juli_backend.repositories.shopee_credentials import ShopeeCredentialRepo

    for model in (TikTokCredential, IngestToken, ProductionWriteShop):
        found = await session.scalar(
            select(func.count()).select_from(model).where(model.shop_id == shop_id)
        )
        if found:
            return True
    # a Shopee API grant (any app, any status) also proves the shop was connected
    return bool(await ShopeeCredentialRepo(session).list_for_shop(shop_id))


async def _has_connector_data(session: AsyncSession, shop_id: uuid.UUID) -> bool:
    """A payload a Connector posted (``token_id`` set); the loader always posts NULL."""
    from juli_backend.models.ingest import IngestRawPayload

    found = await session.scalar(
        select(IngestRawPayload.id)
        .where(IngestRawPayload.shop_id == shop_id, IngestRawPayload.token_id.is_not(None))
        .limit(1)
    )
    return found is not None


@dataclass
class LoadReport:
    shop_id: uuid.UUID
    created: bool
    outcome: Counter[str]
    days_materialized: int
    decisions: decisions.DecisionsReport | None = None
    #: rows of the old window's generated data the load replaced
    deleted: int = 0


#: deletes the shop's generated data, returns the row count
Replace = Callable[[async_sessionmaker[AsyncSession], uuid.UUID], Awaitable[int]]


async def _replace_on_this_connection(
    factory: async_sessionmaker[AsyncSession], shop_id: uuid.UUID
) -> int:
    return (await reset.replace_generated(factory, shop_id)).total


async def ensure_shop(
    factory: async_sessionmaker[AsyncSession],
    shopee_shop_id: str,
    *,
    shop_id: uuid.UUID | None = None,
    now: datetime,
) -> tuple[uuid.UUID, bool]:
    """The sample shop's id (created with its user and :data:`SAMPLE_CONSENT_SCOPES` when absent).

    A new shop is INSERTed with ``kind = 'sample'`` (fleet-wide reads skip sample shops, migration
    133; since migration 152 ``juli_app`` cannot UPDATE ``shops.kind``). An existing shop must
    already be tagged ``'sample'``: retagging a shop is the spoofing vector (a real shop dressed as
    the sample shop), so it is refused, never done. It gets any consent scope it lacks (an older
    load had ``service`` only).
    """
    from juli_backend.database import Shop, User
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.ingest import connect_shopee_shop

    check_new_shopee_id(shopee_shop_id)
    if shop_id in FORBIDDEN_SHOP_IDS:
        raise SampleShopRefused(f"shop {shop_id} is never written by the sample loader")
    async with factory() as session:
        if shop_id is not None:
            # a known id: read and check it under its own scope, so the worker's ``juli_app``
            # (RLS) sees the shop row and its credentials (migration 053); the owner sees all
            async with with_shop_scope(session, shop_id):
                existing = await session.get(Shop, shop_id)
                changed = existing is not None and await _check_existing(session, existing, now)
            if changed:
                await session.commit()
        else:
            existing = (
                await session.execute(select(Shop).where(Shop.shopee_shop_id == shopee_shop_id))
            ).scalar_one_or_none()
            if existing is not None and await _check_existing(session, existing, now):
                await session.commit()
        if existing is not None:
            return existing.id, False
        if shop_id is not None:
            raise SampleShopRefused(f"shop {shop_id} does not exist; the loader creates its own")
        user = User(id=uuid.uuid4())  # nullable contact column left unset (#1972)
        session.add(user)
        await session.flush()
        shop = await connect_shopee_shop(
            session,
            user_id=user.id,
            shop_name=SAMPLE_SHOP_NAME,
            shopee_shop_id=shopee_shop_id,
            kind=SAMPLE_SHOP_KIND,
        )
        for scope in SAMPLE_CONSENT_SCOPES:
            await _grant(session, shop.id, now, scope=scope)
        await session.commit()
        return shop.id, True


async def _check_existing(session: AsyncSession, existing: Shop, now: datetime) -> bool:
    """Refuse a shop the loader did not create (or not tagged ``'sample'``: never retagged);
    grant a missing scope.

    True when something changed (the caller commits)."""
    from juli_backend.services.consent import has_consent

    check_target(
        existing.id,
        platform=existing.platform,
        shopee_shop_id=existing.shopee_shop_id,
        has_credentials=await _has_credentials(session, existing.id),
        has_connector_data=await _has_connector_data(session, existing.id),
    )
    if existing.kind != SAMPLE_SHOP_KIND:
        raise SampleShopRefused(
            f"target shop is tagged {existing.kind!r}, not {SAMPLE_SHOP_KIND!r}: "
            "the sample loader never retags a shop"
        )
    missing = [
        scope
        for scope in SAMPLE_CONSENT_SCOPES
        if not await has_consent(session, existing.id, scope)
    ]
    for scope in missing:
        await _grant(session, existing.id, now, scope=scope)
    return bool(missing)


async def _grant(session: AsyncSession, shop_id: uuid.UUID, now: datetime, *, scope: str) -> None:
    from juli_backend.services.consent import grant_consent

    await grant_consent(
        session,
        shop_id,
        scope=scope,
        method="contract_paper",
        terms_version="sample-shop",
        evidence_ref="synthetic sample shop; no client data",
        granted_by="juli operator (sample shop loader)",
        granted_at=now,
    )


async def load(
    factory: async_sessionmaker[AsyncSession],
    sample: SampleShop,
    *,
    shop_id: uuid.UUID | None = None,
    now: datetime | None = None,
    replace: Replace | None = None,
) -> LoadReport:
    """Ensure the shop, replace its generated data, write its costs, ingest every post, rebuild the
    stored daily rows.

    ``replace`` deletes the shop's generated data (default ``reset.replace_generated``, the
    operator's owner connection); its row count lands in :attr:`LoadReport.deleted`."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.repositories import utc_now_naive
    from juli_backend.services.kpi_cache import data_version
    from juli_backend.services.shop_inputs import Actor, RuleChange, write_versions
    from juli_backend.services.shop_rules.rules import PACK_COUNT, SKU_COST
    from juli_backend.services.shopee_analytics import materialize

    now = now or utc_now_naive()
    if sample.end_date > (now + timedelta(hours=7)).date():
        raise SampleShopRefused(f"--end-date {sample.end_date} is in the future (GMT+7)")
    sid, created = await ensure_shop(factory, sample.shopee_shop_id, shop_id=shop_id, now=now)
    # A reload replaces the generated data of its window entirely (a new --end-date must not keep
    # the old window's order lines); reviewers' cards and the like stay. Same as a fresh load.
    deleted = await (replace or _replace_on_this_connection)(factory, sid)
    # Costs first: with no data day yet, saving them rebuilds nothing.
    async with factory() as session:
        async with with_shop_scope(session, sid):
            await write_versions(
                session,
                sid,
                [RuleChange(SKU_COST, scope, cost) for scope, cost in sorted(sample.costs.items())]
                + [
                    RuleChange(PACK_COUNT, scope, n)
                    for scope, n in sorted(sample.pack_counts.items())
                ],
                actor=Actor("team", None),
                reason=COST_REASON,
                now=now.replace(tzinfo=UTC),
            )
        await session.commit()
    # ETL-R2: every post's ``shop.ingested`` event is held (``events.take_pending``), not handed
    # to a chain per post; the loader rebuilds every day once (`backfill_shop`) and hands all the
    # events to ONE chain of the shop after the load (its stock reads, then its cards).
    held: list[events.ShopIngested] = []
    # the catalogue reads after the first one carry the title change: the seller changes the title
    # (decisions.run) before the Connector reads the new name
    catalogs = [i for i, p in enumerate(sample.posts) if p.dataset == "item_catalog"]
    late_ix = set(catalogs[1:]) if sample.title_change else set()
    early = [p for i, p in enumerate(sample.posts) if i not in late_ix]
    late = [p for i, p in enumerate(sample.posts) if i in late_ix]
    outcome = await _ingest_all(factory, early, sid, now, held)
    async with factory() as session:
        async with with_shop_scope(session, sid):
            report = await materialize.backfill_shop(session, sid)
        await session.commit()
    await data_version.bump([sid])  # B8: retire the sample shop's cached reads

    async def ingest_late() -> None:
        outcome.update(await _ingest_all(factory, late, sid, now, held))

    made = await decisions.run(factory, sample, sid, now=now, ingest_late=ingest_late)
    if late and made.skipped:  # a re-run: the late posts are duplicates, post them all the same
        await ingest_late()
    await _load_sc_advisor(factory, sid, sample.end_date, now)
    await _mark_loaded(factory, sid, sample.end_date, now)  # last: only a finished load marks
    await data_version.flush_pending()  # land the bumps of every commit above
    events.dispatch(held)  # one chain for the whole load (never raises)
    return LoadReport(sid, created, outcome, report.days_written, made, deleted)


async def _load_sc_advisor(
    factory: async_sessionmaker[AsyncSession], sid: uuid.UUID, end: date, now: datetime
) -> None:
    """SCA-S1: the week's fixed Seller Centre advisor reads (``sc_advisor``), stored by the same
    ingest step a Connector post reaches; never a Connector or Shopee call."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.sample_shop.sc_advisor import load_sc_advisor

    async with factory() as session:
        async with with_shop_scope(session, sid):
            await load_sc_advisor(session, sid, end, now=now)
        await session.commit()


async def _mark_loaded(
    factory: async_sessionmaker[AsyncSession], sid: uuid.UUID, end: date, now: datetime
) -> None:
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.models.ingest import IngestDatasetStatus

    async with factory() as session:
        async with with_shop_scope(session, sid):
            # the loaded datasets' own newest stamp (end day 23:30 GMT+7), not now(): readers
            # that take the newest stamp over the shop's rows (the channel split's "updated
            # at") must not move because of the marker
            stamp = await session.scalar(
                select(
                    func.max(
                        func.coalesce(
                            IngestDatasetStatus.last_captured_at,
                            IngestDatasetStatus.last_ingest_at,
                        )
                    )
                ).where(
                    IngestDatasetStatus.shop_id == sid,
                    IngestDatasetStatus.dataset != LOADED_MARKER,
                )
            )
            stamp = stamp or now
            row = await session.scalar(_marker_query(sid))
            if row is None:
                row = IngestDatasetStatus(shop_id=sid, platform="shopee", dataset=LOADED_MARKER)
                session.add(row)
            row.last_period_end = end
            row.last_captured_at = stamp
            row.last_ingest_at = stamp
            row.last_source = SAMPLE_SHOP_KIND
            row.updated_at = stamp
        await session.commit()


def _marker_query(sid: uuid.UUID) -> Select[tuple[IngestDatasetStatus]]:
    from juli_backend.models.ingest import IngestDatasetStatus

    return select(IngestDatasetStatus).where(
        IngestDatasetStatus.shop_id == sid,
        IngestDatasetStatus.platform == Platform.shopee,
        IngestDatasetStatus.dataset == LOADED_MARKER,
    )


async def loaded_through(session: AsyncSession, shop_id: uuid.UUID) -> date | None:
    """The end date of the shop's last load that FINISHED (its marker), None when the last load
    stopped midway or none ran (the caller sets the shop scope)."""
    row = await session.scalar(_marker_query(shop_id))
    return row.last_period_end if row is not None else None


async def _ingest_all(
    factory: async_sessionmaker[AsyncSession],
    posts: list[Post],
    sid: uuid.UUID,
    now: datetime,
    held: list[events.ShopIngested],
) -> Counter[str]:
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services import ingest as svc

    outcome: Counter[str] = Counter()
    for post in posts:
        body_dict = dict(post.body)
        captured = datetime.fromisoformat(body_dict["captured_at"])
        if captured.astimezone(UTC).replace(tzinfo=None) > now:
            body_dict["captured_at"] = now.replace(tzinfo=UTC).isoformat()
        async with factory() as session:
            try:
                async with with_shop_scope(session, sid):
                    result = await svc.ingest(
                        session,
                        shop_id=sid,
                        platform="shopee",
                        dataset=post.dataset,
                        body=svc.IngestBody.model_validate(body_dict),
                        token_id=None,
                        now=now,
                    )
                held.extend(events.take_pending(session))  # one chain after the load
                await session.commit()
            except svc.IngestRejected as exc:
                await session.rollback()
                raise SampleShopRefused(
                    f"gateway refused {post.dataset}: {exc.code} {exc.errors[:3]}"
                ) from None
        outcome["duplicate" if result.duplicate else "stored"] += 1
    return outcome


__all__ = [
    "COST_REASON",
    "FORBIDDEN_SHOP_IDS",
    "LOADED_MARKER",
    "SAMPLE_CONSENT_SCOPES",
    "SAMPLE_SHOPEE_SHOP_ID",
    "SAMPLE_SHOPEE_SHOP_ID_MAX",
    "SAMPLE_SHOPEE_SHOP_ID_MIN",
    "SAMPLE_SHOP_KIND",
    "LoadReport",
    "Replace",
    "SampleShopRefused",
    "check_new_shopee_id",
    "check_target",
    "ensure_shop",
    "in_reserved_range",
    "load",
    "loaded_through",
]
