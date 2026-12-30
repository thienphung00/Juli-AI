#!/usr/bin/env python3
"""fasttrack/bin/smoke_deploy.py --shop ID [--base-url URL] [--templates]

Post-deploy smoke: does every card kind and every Chat template produce real CONTENT on a shop?
PASS is decided on content, never on the HTTP status.

Catalogue (imported, never listed here): kinds = `analytics_agent.levers.card_kinds()`,
templates = `analytics_agent.types.TEMPLATES`.

Two modes (read-only unless --templates):
- in-process (default when JULI_API_TOKEN is unset): calls `ServiceCardEngine.engine_card`, the
  same function Chat's draft_card uses, at THIS checkout's code, over the read-only DSN
  (`~/.juli-prod-ro.dsn`) with `default_transaction_read_only=on`. Nothing is written or saved.
- HTTP (`--base-url`, token in env JULI_API_TOKEN, never printed): GET only. Card kinds are read
  from `/demo/shopee/recommendations` (a kind with no card there is FAIL: use in-process).

Templates (`--templates`, HTTP only, PAID): POST /demo/juli/ask once per template, read the SSE
stream. Each run is one cheap-model answer (about 0.004 USD, estimate; the printed total is the sum
of `done.cost_usd`). It also writes a conversation row on the target, so it needs the owner's OK.

Exit 1 on any FAIL. Live output holds shop data: keep it under $JULI_WORK_DIR/<batch>/live/ (default ~/Juli-AI-v2/work).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

VN = ZoneInfo("Asia/Ho_Chi_Minh")
DSN_FILE = Path("~/.juli-prod-ro.dsn").expanduser()
#: Postgres application_name of the RO connection (pg_stat_activity); each tool sets its own
#: ("ro:live_check", ...) before `ro_engine()` so egress is attributable by caller (EG-1).
APPLICATION_NAME = "ro:smoke_deploy"
#: estimate per template run (USD, cheap model); printed beside the measured total
EST_USD_PER_TEMPLATE = 0.004
#: keys that carry the engine's internal spec, not a figure shown to the seller
_NOT_FIGURES = frozenset({"_spec"})

PASS, FAIL, GAP, NO_DATA = "PASS", "FAIL", "GAP", "NO DATA"


@dataclass(frozen=True)
class Row:
    group: str  # "card" | "template"
    name: str
    status: str
    detail: str
    cost_usd: float = 0.0


# ------------------------------------------------------------------ catalogue (imported)
def load_catalogue() -> tuple[list[str], list[Any]]:
    """The kinds and templates the deployed code knows. Imported, so a new kind is covered."""
    from juli_backend.services.analytics_agent.levers import card_kinds
    from juli_backend.services.analytics_agent.types import TEMPLATES

    return card_kinds(), list(TEMPLATES)


def metric_terms() -> list[str]:
    """Words that show an answer talks about a metric: registry Vietnamese labels + metric ids."""
    from juli_backend.services.metrics.registry import METRICS

    terms = {m.label_vi.casefold() for m in METRICS.values() if len(m.label_vi) >= 3}
    return sorted(terms)


# ------------------------------------------------------------------ content checks (pure)
def figures(obj: Any) -> list[float]:
    """Every number inside a card, internal `_spec` blocks left out (bools are not figures)."""
    out: list[float] = []
    if isinstance(obj, bool):
        return out
    if isinstance(obj, int | float):
        return [float(obj)]
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k not in _NOT_FIGURES:
                out += figures(v)
    elif isinstance(obj, list | tuple):
        for v in obj:
            out += figures(v)
    return out


def check_card(resp: dict[str, Any] | None) -> tuple[str, str]:
    """A card passes when it has a title, at least one version with a result, and figures that are
    not all zero. A refusal (`ok: False`) fails with its reason code."""
    if not resp or not resp.get("ok"):
        return FAIL, f"no card: {(resp or {}).get('reason', 'empty response')}"
    card = resp.get("card") or {}
    if not card.get("title"):
        return FAIL, "card has no title"
    versions = [v for v in card.get("versions") or [] if v.get("result")]
    if not versions:
        return FAIL, "no version with a result"
    nums = figures([v.get("result") for v in versions]) + figures(card.get("predicted"))
    if not nums:
        return FAIL, "no figures in the card's results"
    if all(n == 0 for n in nums):
        return FAIL, f"all {len(nums)} figures are 0"
    return (
        PASS,
        f"{len(versions)} version(s), {len(nums)} figures, source={resp.get('source', '?')}",
    )


def check_template(answer: str, terms: Iterable[str]) -> tuple[str, str]:
    """A template answer passes when it is non-empty and names at least one registry metric."""
    text = (answer or "").strip()
    if not text:
        return FAIL, "empty answer"
    low = text.casefold()
    hit = next((t for t in terms if t in low), None)
    if hit is None:
        return FAIL, "answer names no metric"
    return PASS, f"{len(text)} chars, mentions '{hit}'"


# ------------------------------------------------------------------ orchestration (pure)
CardFetch = Callable[[str], Awaitable[dict[str, Any]]]
TemplateRun = Callable[[str], Awaitable[tuple[str, float]]]

#: owner decisions (state.py decide): a kind with no generator is a deferred GAP, never a failure
NO_SPEC_BUILDER = "no_generator_for_kind"
#: the generator found no trigger on this shop: build the kind the Tu tao way instead
NOTHING_FOUND = "generator_returned_none"


@dataclass(frozen=True)
class ShopCards:
    """One shop's card source: `fetch(kind)` through the daily job's path, and `fallback(kind)`
    that builds the kind from the shop's top product (None where the mode cannot)."""

    label: str
    fetch: CardFetch
    fallback: CardFetch | None = None


async def _one_shop(sc: ShopCards, kind: str) -> tuple[str, str]:
    try:
        resp = await sc.fetch(kind)
        if resp and not resp.get("ok"):
            reason = resp.get("reason")
            if reason == NO_SPEC_BUILDER:
                return GAP, "GAP (deferred): no generator for this kind"
            if reason == NOTHING_FOUND:
                if sc.fallback is None:
                    return FAIL, "NO TRIGGER, and this mode has no builder (use in-process)"
                built = await sc.fallback(kind)
                code = str((built or {}).get("refusal") or "").split(":", 1)[0]
                if not (built or {}).get("ok") and code in no_source_data_codes():
                    return NO_DATA, f"NO DATA: the shop has no source data for this kind ({code})"
                status, detail = check_card(built)
                return status, f"NO TRIGGER, top-product card: {detail}"
        return check_card(resp)
    except Exception as exc:  # one broken kind must not hide the others
        return FAIL, _raised(exc)


def _raised(exc: BaseException) -> str:
    """Type and SQLSTATE only: a DB message can carry row values or the host."""
    code = getattr(exc, "sqlstate", None) or getattr(getattr(exc, "orig", None), "sqlstate", None)
    return f"raised {type(exc).__name__}" + (f" (sqlstate {code})" if code else "")


def _combine(results: list[tuple[str, str, str]]) -> tuple[str, str]:
    """A kind PASSes if it passes on any shop; GAP only when every shop says GAP."""
    statuses = {s for _, s, _ in results}
    if PASS in statuses:
        status = PASS
    elif statuses <= {GAP, NO_DATA}:
        status = NO_DATA if NO_DATA in statuses else GAP
    else:
        status = FAIL
    if len(results) == 1:
        return status, results[0][2]
    return status, " | ".join(f"{lab}: {st} {d}" for lab, st, d in results)


async def run_smoke(
    kinds: list[str],
    templates: list[Any],
    shops: list[ShopCards],
    run_template: TemplateRun | None,
    terms: list[str],
) -> list[Row]:
    rows: list[Row] = []
    for kind in kinds:
        per = []
        for sc in shops:
            st, d = await _one_shop(sc, kind)
            per.append((sc.label, st, d))
        status, detail = _combine(per)
        rows.append(Row("card", kind, status, detail))
    if run_template is not None:
        for t in templates:
            try:
                answer, cost = await run_template(t.key)
                status, detail = check_template(answer, terms)
            except Exception as exc:
                answer, cost = "", 0.0
                status, detail = FAIL, _raised(exc)
            rows.append(Row("template", t.key, status, detail, cost))
    return rows


def render(rows: list[Row], templates_run: bool, n_templates: int) -> str:
    w = max((len(r.name) for r in rows), default=10)
    lines = [f"{'group':9} {'name':{w}} {'status':6} detail"]
    lines += [f"{r.group:9} {r.name:{w}} {r.status:6} {r.detail}" for r in rows]
    fails = sum(r.status == FAIL for r in rows)
    gaps = sum(r.status == GAP for r in rows)
    nodata = sum(r.status == NO_DATA for r in rows)
    spent = sum(r.cost_usd for r in rows)
    if templates_run:
        cost = f"LLM cost measured {spent:.4f} USD ({n_templates} template runs)"
    else:
        cost = (
            f"LLM cost 0.0000 USD (templates not run; one run per template would be about "
            f"{n_templates * EST_USD_PER_TEMPLATE:.3f} USD estimated)"
        )
    lines.append(
        f"SMOKE cards={sum(r.group == 'card' for r in rows)} "
        f"templates={sum(r.group == 'template' for r in rows)} fail={fails} gap={gaps} no_data={nodata} | {cost}"
    )
    return "\n".join(lines)


#: the smoke's own reason: the shop has no keyword data (or no listing), decided BEFORE the engine
#: is called. An engine "no keywords chosen" refusal is an input fault and stays a FAIL.
SMOKE_NO_KEYWORD_DATA = "smoke_no_keyword_data"


def no_source_data_codes() -> set[str]:
    """Refusal codes that mean "no source data" (not a bad input): the engine's own set plus the
    smoke's pre-engine reason."""
    from juli_backend.services.shopee_recommendations.manual import NO_SOURCE_DATA

    return {*NO_SOURCE_DATA, SMOKE_NO_KEYWORD_DATA}


def listing_inputs(kind: str, listing: Any) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    """Inputs the title / keyword kinds need, taken from the shop's own listing data (read-only):
    the product's real title, a real keyword. Returns (inputs, extra, refusal_code); a shop without
    keyword data gives the smoke's own `smoke_no_keyword_data` reason (NO DATA), decided before the engine runs."""
    if kind == "title":
        title = getattr(listing, "title", None)
        if not title:
            return {}, {}, "no_listing"
        core = [k.keyword for k in listing.core()]
        return {"title": title}, {"current_title": title, "core": core}, None
    if kind == "keyword":
        kws = list(getattr(listing, "keywords", None) or ())
        if not kws:
            return {}, {}, SMOKE_NO_KEYWORD_DATA
        core = [k.keyword for k in listing.core()]
        side = [k for k in kws if k.role != "chinh"]
        promote = (side or kws)[0].keyword
        return {"promote": promote, "demote": None}, {"core_before": core}, None
    return {}, {}, None


# ------------------------------------------------------------------ top-product (Tu tao) variant
def top_product_variant(
    kind: str, item: str | None, campaign_key: str | None, listing: Any = None
) -> dict[str, Any]:
    """A Tu tao variant of `kind` on the shop's top product: every slider at its midpoint (snapped
    to its step); the acceptance defaults then move them, as for a generated card. A shop-level
    kind takes no item; a campaign kind takes the campaign the product is in."""
    from juli_backend.services.shopee_recommendations.kinds import spec

    s = spec(kind)
    inputs: dict[str, Any] = {}
    for sl in s.sliders:
        mid = sl.minimum + (sl.maximum - sl.minimum) / 2
        step = sl.step or 1
        v = round(mid / step) * step
        v = min(max(v, sl.minimum), sl.maximum)
        inputs[sl.key] = int(v) if float(v).is_integer() else v
    extra_in, extra, _ = listing_inputs(kind, listing)
    inputs.update(extra_in)
    return {
        "label": None,
        "change_kind": kind,
        "items": [item] if item and s.subject_type != "shop" else [],
        "extra": extra,
        "inputs": inputs,
        "campaign_key": campaign_key if s.subject_type == "campaign" else None,
    }


async def build_top_product_card(
    factory: Any, shop: uuid.UUID, as_of: date, kind: str, item: str | None
) -> dict[str, Any]:
    """The seller-created path (`manual.build_variant` + `versions.build_versions`, as
    `ServiceCardEngine.build_custom` does) on the top product with the acceptance defaults, then
    `service.store_results`. Read-only: the session is rolled back, nothing is saved."""
    from juli_backend.services.analytics_agent.cards_service import _brief
    from juli_backend.services.shopee_recommendations import manual, service, versions
    from juli_backend.services.shopee_recommendations.loader import load_env

    now = datetime(as_of.year, as_of.month, as_of.day, 12)
    async with factory() as s:
        try:
            await assert_read_only(s)
            env = await load_env(s, shop, as_of=as_of, now=now)
            if env is None:
                return {"ok": False, "reason": "no_shopee_data"}
            camp = None
            if env.view.ads.campaigns:
                camp = next((c.key for c in env.view.ads.campaigns if item in c.products), None)
                camp = camp or env.view.ads.campaigns[0].key
            listing = env.listings.get(item) if item else None
            _, _, why_not = listing_inputs(kind, listing)
            if why_not:
                return {"ok": False, "reason": f"refused:{why_not}", "refusal": why_not}
            variant = top_product_variant(kind, item, camp, listing)
            from juli_backend.services.shopee_recommendations.kinds import spec

            if spec(kind).subject_type == "item" and not item:
                return {"ok": False, "reason": "no_input: the shop has no product with sales"}
            if spec(kind).subject_type == "campaign" and not camp:
                return {"ok": False, "reason": "no_input: the shop has no ads campaign"}
            cand = manual.candidate_of(variant)
            service.apply_acceptance_defaults(env, cand)
            variant["inputs"] = dict(cand.inputs)
            card, why = manual.build_variant(env, variant, now=now)
            if card is None:
                code = (why or {}).get("code", "?")
                return {"ok": False, "reason": f"refused:{code}", "refusal": code}
            card["versions"] = versions.build_versions(
                env, manual.candidate_of(variant), card, now=now
            )
            # Runs the real store path inside a READ ONLY transaction that is always rolled
            # back below: a write the engine attempts surfaces here as a FAIL, never as data.
            await service.store_results(s, shop, env, [card], now=now)
            return {"ok": True, "kind": kind, "item": item, "source": "tu_tao_top_product",
                    "card": _brief(card)}  # fmt: skip
        finally:
            await s.rollback()


# ------------------------------------------------------------------ read-only database (shared)
POOL_TIMEOUT_SECONDS = 30
DEFAULT_LIMIT_SECONDS = 600
EXIT_LIMIT = 3


def ro_session_settings() -> tuple[str, ...]:
    """`dryrun_job.RO_SESSION_SETTINGS`: the one list of server-side session guards."""
    import importlib.util

    here = Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location("dryrun_job", here / "dryrun_job.py")
    assert spec and spec.loader
    mod = sys.modules.get("dryrun_job")
    if mod is None:
        mod = importlib.util.module_from_spec(spec)
        sys.modules["dryrun_job"] = mod
        spec.loader.exec_module(mod)
    return tuple(mod.RO_SESSION_SETTINGS)


def ro_engine() -> Any:
    """Async engine over the read-only DSN; every transaction defaults to READ ONLY.

    ONE connection per run (pool_size 1, max_overflow 0): a second checkout while the first is held
    waits `POOL_TIMEOUT_SECONDS` and then raises, it never opens a second prod session. Every new
    connection runs `RO_SESSION_SETTINGS` (idle-in-transaction timeout, keepalives) first."""
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import create_async_engine

    dsn = DSN_FILE.read_text().strip()
    dsn = dsn.replace("postgresql://", "postgresql+asyncpg://", 1).split("?")[0]
    # Supavisor overwrites the startup application_name ("Supavisor"); a SET after connect sticks.
    settings = [*ro_session_settings(), f"SET application_name = '{APPLICATION_NAME}'"]
    eng = create_async_engine(
        dsn,
        pool_size=1,
        max_overflow=0,
        pool_timeout=POOL_TIMEOUT_SECONDS,
        connect_args={
            "ssl": "require",
            "statement_cache_size": 0,
            "server_settings": {
                "default_transaction_read_only": "on",
                "application_name": APPLICATION_NAME,  # direct connections; see SET below
            },
        },
    )

    event.listen(eng.sync_engine, "connect", lambda conn, _rec: apply_ro_settings(conn, settings))
    return eng


def apply_ro_settings(dbapi_connection: Any, settings: Iterable[str]) -> None:
    """Run the session guards on a fresh driver connection and commit them (a SET inside an open
    transaction is lost when that transaction rolls back)."""
    cur = dbapi_connection.cursor()
    for statement in settings:
        cur.execute(statement)
    cur.close()
    dbapi_connection.commit()


async def with_wall_limit(coro: Any, limit_seconds: float) -> int:
    """Run `coro` (returns an exit code); past the limit print why and return `EXIT_LIMIT`."""
    try:
        return await asyncio.wait_for(coro, timeout=limit_seconds)
    except asyncio.TimeoutError:
        print(
            f"STOPPED: wall-clock limit of {limit_seconds:g}s reached (--limit-seconds); "
            "the connection is closed, the result is incomplete",
            file=sys.stderr,
        )
        return EXIT_LIMIT
    except TimeoutError:
        print("STOPPED: timed out waiting for the single read-only connection", file=sys.stderr)
        return EXIT_LIMIT


async def assert_read_only(session: Any) -> None:
    from sqlalchemy import text

    got = (await session.execute(text("show transaction_read_only"))).scalar_one()
    if got != "on":
        raise SystemExit("refusing to run: the session is not READ ONLY")


def yesterday_vn(now: datetime | None = None) -> date:
    return ((now or datetime.now(VN)).astimezone(VN) - timedelta(days=1)).date()


# ------------------------------------------------------------------ in-process cards
async def in_process_cards(eng: Any, shop: uuid.UUID, as_of: date, label: str) -> ShopCards:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from juli_backend.services.analytics_agent.cards_service import ServiceCardEngine

    factory = async_sessionmaker(eng, expire_on_commit=False)
    async with factory() as s:
        await assert_read_only(s)
        top = (
            await s.execute(
                text(
                    "select item_id from product_metrics_daily where shop_id=:s and "
                    "day between :a and :b group by item_id order by sum(gmv) desc limit 1"
                ),
                {"s": shop, "a": as_of - timedelta(days=27), "b": as_of},
            )
        ).scalar()
        await s.rollback()
    engine = ServiceCardEngine(factory, shop)

    async def fetch(kind: str) -> dict[str, Any]:
        item = top if engine.needs_item(kind) else None
        out = await engine.engine_card(kind, item, as_of)
        if not out.get("ok") and out.get("reason") == "kind_needs_a_product" and top:
            out = await engine.engine_card(kind, top, as_of)
        return out

    async def fallback(kind: str) -> dict[str, Any]:
        return await build_top_product_card(factory, shop, as_of, kind, top)

    return ShopCards(label, fetch, fallback)


# ------------------------------------------------------------------ HTTP
def _headers(shop: str, token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Shop-Id": shop}


def _cards_in(body: Any) -> list[dict[str, Any]]:
    if isinstance(body, list):
        return [c for c in body if isinstance(c, dict)]
    if isinstance(body, dict):
        for k in ("cards", "items", "recommendations", "data"):
            if isinstance(body.get(k), list):
                return [c for c in body[k] if isinstance(c, dict)]
    return []


def http_cards(
    base_url: str, shop: str, token: str, label: str
) -> tuple[ShopCards, Callable[[], Any]]:
    import httpx

    client = httpx.AsyncClient(base_url=base_url, headers=_headers(shop, token), timeout=60)
    cache: dict[str, Any] = {}

    async def fetch(kind: str) -> dict[str, Any]:
        if "list" not in cache:
            r = await client.get("/demo/shopee/recommendations", params={"queue": "all"})
            r.raise_for_status()
            cache["list"] = _cards_in(r.json())
        for c in cache["list"]:
            if kind in (c.get("change_kind"), c.get("kind")):
                cid = c.get("id") or c.get("card_id")
                detail = c
                if cid:
                    d = await client.get(f"/demo/shopee/recommendations/{cid}")
                    d.raise_for_status()
                    detail = d.json()
                return {"ok": True, "kind": kind, "source": "http_card", "card": detail}
        return {"ok": False, "reason": "no card of this kind on the shop (use in-process)"}

    return ShopCards(label, fetch), client.aclose


def http_templates(base_url: str, shop: str, token: str) -> tuple[TemplateRun, Callable[[], Any]]:
    import httpx

    client = httpx.AsyncClient(base_url=base_url, headers=_headers(shop, token), timeout=180)

    async def run(key: str) -> tuple[str, float]:
        r = await client.post("/demo/juli/ask", json={"template": key})
        r.raise_for_status()
        mid = r.json()["message_id"]
        return await read_stream(client, mid)

    return run, client.aclose


def parse_sse(lines: Iterable[str]) -> Iterable[tuple[str, dict[str, Any]]]:
    """`event:` / `data:` pairs of the Juli answer stream."""
    event = None
    for line in lines:
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:") and event:
            try:
                yield event, json.loads(line[5:].strip() or "{}")
            except json.JSONDecodeError:
                yield event, {}
        elif not line.strip():
            event = None


def answer_of(events: Iterable[tuple[str, dict[str, Any]]]) -> tuple[str, float]:
    """The final text (text_replace wins over deltas) and the run's cost from `done`."""
    text, cost = "", 0.0
    for etype, data in events:
        payload = data.get("payload", data)
        if etype == "text_delta":
            text += str(payload.get("text", ""))
        elif etype == "text_replace":
            text = str(payload.get("text", ""))
        elif etype == "done":
            cost = float(payload.get("cost_usd", 0.0) or 0.0)
        elif etype == "error":
            raise RuntimeError(f"stream error: {payload.get('code', 'unknown')}")
    return text, cost


async def read_stream(client: Any, message_id: str) -> tuple[str, float]:
    lines: list[str] = []
    terminal = False
    async with client.stream("GET", f"/demo/juli/messages/{message_id}/events") as resp:
        resp.raise_for_status()
        async for line in resp.aiter_lines():
            lines.append(line)
            if line.startswith(("event: done", "event: error")):
                terminal = True
            elif terminal and line.startswith("data:"):
                break  # the terminal event's payload has arrived
    return answer_of(parse_sse(lines))


# ------------------------------------------------------------------ main
async def amain(args: argparse.Namespace) -> int:
    kinds, templates = load_catalogue()
    token = os.environ.get("JULI_API_TOKEN", "")
    http = bool(args.base_url) and bool(token)
    if args.base_url and not token:
        print("JULI_API_TOKEN is not set: running in-process instead of HTTP", file=sys.stderr)
    if args.templates and not http:
        print("--templates needs --base-url and JULI_API_TOKEN (HTTP only)", file=sys.stderr)
        return 2
    closers: list[Callable[[], Any]] = []
    shops: list[ShopCards] = []
    if http:
        for i, sid in enumerate(args.shop, 1):
            sc, close = http_cards(args.base_url, sid, token, f"shop{i}")
            shops.append(sc)
            closers.append(close)
    else:
        as_of = date.fromisoformat(args.as_of) if args.as_of else yesterday_vn()
        eng = ro_engine()
        closers.append(eng.dispose)
        for i, sid in enumerate(args.shop, 1):
            shops.append(await in_process_cards(eng, uuid.UUID(sid), as_of, f"shop{i}"))
        print(f"mode=in-process as_of={as_of} (Asia/Ho_Chi_Minh), READ ONLY, shops={len(shops)}")
    run_t: TemplateRun | None = None
    if args.templates:
        run_t, close_t = http_templates(args.base_url, args.shop[0], token)
        closers.append(close_t)
    try:
        rows = await run_smoke(kinds, templates, shops, run_t, metric_terms())
    finally:
        for c in closers:
            await c()
    report = render(rows, args.templates, len(templates))
    print(report)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(report + "\n")
    return 1 if any(r.status == FAIL for r in rows) else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument(
        "--shop",
        action="append",
        required=True,
        help="shop id (state.py facts, never source); repeat for several",
    )
    ap.add_argument("--base-url", help="deployed API; omit for in-process")
    ap.add_argument("--as-of", help="YYYY-MM-DD, in-process only (default: yesterday, Vietnam)")
    ap.add_argument("--templates", action="store_true", help="PAID: run each Chat template once")
    ap.add_argument("--out", help="write the table here (under $JULI_WORK_DIR/<batch>/live/)")
    ap.add_argument(
        "--limit-seconds",
        type=float,
        default=DEFAULT_LIMIT_SECONDS,
        help="hard wall-clock limit; exits 3 when reached (default 600)",
    )
    args = ap.parse_args(argv)
    return asyncio.run(with_wall_limit(amain(args), args.limit_seconds))


if __name__ == "__main__":
    sys.exit(main())
