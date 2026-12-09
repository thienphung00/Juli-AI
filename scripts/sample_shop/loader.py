"""Load the synthetic shop: JSONL for a dry run, or in-process into a LOCAL database.

    python -m scripts.sample_shop --end-date 2026-11-10 --dry-run --out /tmp/sample
    python -m scripts.sample_shop --end-date 2026-11-10 --database-url postgresql://...@127.0.0.1/db

``--database-url`` runs the same ``services.ingest.ingest`` a Connector's POST reaches (consent,
validation, writers, the materialize hook), then ``materialize.backfill_shop``. Safety, all
refusals raised as :class:`SampleShopRefused` before anything is written:

- a database host other than localhost / 127.0.0.1 / ::1 needs ``--allow-remote-database``;
- the loader writes only a shop IT created: platform shopee, ``shopee_shop_id`` inside the
  reserved synthetic range (``catalog.SAMPLE_SHOPEE_SHOP_ID_MIN..MAX``) and no credential
  (TikTok credential, ingest token, production-write row);
- Client shop A and the Juli sandbox shop ids are refused by name.

Re-running is idempotent: the shop is found by its reserved id, every write is an upsert.
No LLM, no network. The load itself is ``juli_backend.services.sample_shop.loader.load`` (b5): the
worker's nightly reload (``juli_backend.sample_shop_reload``) runs the same function.

``--reset`` (``services/sample_shop/reset.py``) first deletes the rows reviewers' actions left
(preview unless ``--yes``), keeping the shop row, consent and the audit log, then loads as above.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.services.sample_shop import reset
from juli_backend.services.sample_shop.generator import SampleShop, generate

# The load itself lives in the backend (b5): the worker's nightly reload runs the same code.
from juli_backend.services.sample_shop.loader import (
    COST_REASON,
    FORBIDDEN_SHOP_IDS,
    SAMPLE_CONSENT_SCOPES,
    SAMPLE_SHOP_KIND,
    SAMPLE_SHOPEE_SHOP_ID,
    SAMPLE_SHOPEE_SHOP_ID_MAX,
    SAMPLE_SHOPEE_SHOP_ID_MIN,
    LoadReport,
    SampleShopRefused,
    check_new_shopee_id,
    check_target,
    ensure_shop,
    in_reserved_range,
    load,
)

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def require_local(url: str, allow_remote: bool) -> None:
    host = urlparse(url).hostname or ""
    if host not in LOCAL_HOSTS and not allow_remote:
        raise SampleShopRefused(
            f"refusing database host {host!r}: the sample loader writes to a local database "
            "unless --allow-remote-database is given"
        )


def write_jsonl(sample: SampleShop, out: Path) -> dict[str, int]:
    """One JSONL file per dataset (a post per line: the exact body a Connector would send)."""
    out.mkdir(parents=True, exist_ok=True)
    counts: Counter[str] = Counter()
    for post in sample.posts:
        with (out / f"{post.dataset}.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(post.body, ensure_ascii=False, sort_keys=True) + "\n")
        counts[post.dataset] += len(post.body["rows"])
    costs = {scope: cost for scope, cost in sorted(sample.costs.items())}
    (out / "shop_inputs_sku_cost.json").write_text(
        json.dumps(costs, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return dict(counts)


def _end_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected YYYY-MM-DD") from None


def main(argv: list[str] | None = None, *, clock: Callable[[], datetime] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--end-date", type=_end_date, help="last day (default: yesterday, GMT+7)")
    parser.add_argument("--dry-run", action="store_true", help="write JSONL only")
    parser.add_argument("--out", type=Path, help="directory for --dry-run")
    parser.add_argument("--database-url", help="a LOCAL Postgres (the gateway runs in-process)")
    parser.add_argument("--shop-id", type=uuid.UUID, help="re-use a shop the loader created")
    parser.add_argument("--allow-remote-database", action="store_true")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="delete the sample shop's rows, then re-seed (preview without --yes)",
    )
    parser.add_argument("--yes", action="store_true", help="with --reset: commit the delete")
    args = parser.parse_args(argv)

    now = (clock or (lambda: datetime.now(UTC).replace(tzinfo=None)))()
    end = args.end_date or (now + timedelta(hours=7)).date() - timedelta(days=1)
    sample = generate(end)
    if args.dry_run:
        if args.out is None:
            parser.error("--dry-run needs --out DIR")
        for name, rows in sorted(write_jsonl(sample, args.out).items()):
            print(f"{name:<24}{rows:>7} rows")
        print(
            f"{len(sample.posts)} posts, {sample.start_date}..{sample.end_date}, "
            f"written to {args.out}"
        )
        return 0
    if not args.database_url:
        parser.error("choose --dry-run or --database-url")
    if args.yes and not args.reset:
        parser.error("--yes only goes with --reset")
    try:
        require_local(args.database_url, args.allow_remote_database)
        if args.reset:
            wiped = asyncio.run(
                _run_reset(args.database_url, sample.shopee_shop_id, args.shop_id, args.yes)
            )
            for table, rows in sorted(wiped.deleted.items()):
                print(f"{table:<48}{rows:>7} rows")
            if not wiped.committed:
                print(
                    f"preview: {wiped.total} rows of shop {wiped.shop_id} would be deleted; "
                    "rolled back. Re-run with --yes to reset."
                )
                return 0
            print(f"deleted {wiped.total} rows of shop {wiped.shop_id}; re-seeding")
        report = asyncio.run(_run(args.database_url, sample, args.shop_id, now))
    except (SampleShopRefused, reset.ResetRefused) as exc:
        print(f"refused: {exc}")
        return 2
    print(
        f"shop {report.shop_id} ({'created' if report.created else 'existing'}); "
        + ", ".join(f"{k}: {v}" for k, v in sorted(report.outcome.items()))
        + f"; {report.days_materialized} days materialized"
    )
    return 0


async def _run(
    database_url: str, sample: SampleShop, shop_id: uuid.UUID | None, now: datetime
) -> LoadReport:
    from sqlalchemy.ext.asyncio import create_async_engine

    from juli_backend.core.config.runtime import async_database_url

    engine = create_async_engine(async_database_url(database_url))
    try:
        return await load(
            async_sessionmaker(engine, expire_on_commit=False), sample, shop_id=shop_id, now=now
        )
    finally:
        await engine.dispose()


async def _run_reset(
    database_url: str, shopee_shop_id: str, shop_id: uuid.UUID | None, commit: bool
) -> reset.ResetReport:
    from sqlalchemy.ext.asyncio import create_async_engine

    from juli_backend.core.config.runtime import async_database_url
    from juli_backend.database import Shop

    engine = create_async_engine(async_database_url(database_url))
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        if shop_id is None:
            async with factory() as session:
                shop_id = await session.scalar(
                    select(Shop.id).where(Shop.shopee_shop_id == shopee_shop_id)
                )
            if shop_id is None:
                raise SampleShopRefused(f"no shop with shopee_shop_id {shopee_shop_id} to reset")
        if shop_id in FORBIDDEN_SHOP_IDS:
            raise SampleShopRefused(f"shop {shop_id} is never written by the sample loader")
        return await reset.wipe(factory, shop_id, commit=commit)
    finally:
        await engine.dispose()


__all__ = [
    "COST_REASON",
    "FORBIDDEN_SHOP_IDS",
    "LOCAL_HOSTS",
    "SAMPLE_CONSENT_SCOPES",
    "SAMPLE_SHOPEE_SHOP_ID",
    "SAMPLE_SHOPEE_SHOP_ID_MAX",
    "SAMPLE_SHOPEE_SHOP_ID_MIN",
    "SAMPLE_SHOP_KIND",
    "LoadReport",
    "SampleShopRefused",
    "check_new_shopee_id",
    "check_target",
    "ensure_shop",
    "in_reserved_range",
    "load",
    "main",
    "require_local",
    "write_jsonl",
]
