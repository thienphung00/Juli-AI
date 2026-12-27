"""ETL-I3 (D602, D659): the ``market`` chain step and its one writer of the three gold tables.

On the unit substrate (SQLite ``session``: no roles, no RLS, no advisory lock; the Postgres proof
is ``tests/integration/test_market_gold_pg.py``):

- the chain order puts ``market`` after ``measurement`` and before ``record``;
- the step skips when the shop's keywords have no new listing rows (no write, logged), and a
  rerun on the same input writes no second row and changes no value (A4);
- a day is rebuilt from ALL its listings, so two shops' runs give identical rows (A3, D568);
- t2 F1: a same-key repost keeps ``extra.seller_flag`` / ``extra.category_path`` (A6);
- migration 166 (literal SQL, Ops-only lane, comments = the models), the registry rows, the
  writer map, the D582 baseline entry and the consumer list (A5, A9, A10).

Every keyword, title, id and price is invented.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import re
import sys
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select

from juli_backend.database.tenant_scoped_tables import TABLE_CLASSIFICATION_MAP
from juli_backend.features.market import facade as market
from juli_backend.features.market.models.market import (
    MarketCategoryBand,
    MarketKeywordDemand,
    MarketListingSnapshot,
    MarketProductGroup,
)
from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.services.metrics import registry
from juli_backend.workers import shop_chain
from tests.support.builders import make_tenant
from tests.support.migration_tail import deferred_tail_down_revision

REPO = Path(__file__).resolve().parents[2]
VERSIONS = REPO / "backend/src/juli_backend/database/migrations/versions"
MIGRATION = VERSIONS / "166_etl_i3_market_job.py"
DEFERRED = REPO / "backend/src/juli_backend/database/migrations/deferred/101_write_mode_backfill.py"
WRITER = "backend/src/juli_backend/features/market/services/market_gold.py"
GOLD_MODELS = (MarketKeywordDemand, MarketCategoryBand, MarketProductGroup)
GOLD_TABLES = tuple(m.__tablename__ for m in GOLD_MODELS)
F_STRING = re.compile(r"""\bf["']""")

KW_A = "nước rửa chén mẫu"
KW_B = "nước giặt mẫu"
BRAND = "Thương Hiệu Mẫu"
#: 09:30 GMT+7 on 30/10/2026, stored naive UTC
CAPTURED = datetime(2026, 10, 30, 2, 30)
DAY = date(2026, 10, 30)
NOW = datetime(2026, 10, 30, 20, 0, tzinfo=UTC)


class _SessionFactory:
    def __init__(self, session: Any) -> None:
        self.session = session

    def __call__(self) -> _SessionFactory:
        return self

    async def __aenter__(self) -> Any:
        return self.session

    async def __aexit__(self, *exc: Any) -> bool:
        return False


async def _shop(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    return shop


async def _seed(session, shop, keyword: str) -> None:
    session.add(
        ShopKeywordSeed(
            id=uuid.uuid4(),
            shop_id=shop.id,
            platform="shopee",
            keyword=keyword,
            pattern="common_phrase",
            item_ids=["1001"],
            role="chinh",
            item_scope="1001",
        )
    )
    await session.flush()


def _card(keyword: str, pos: int, **over: Any) -> MarketListingSnapshot:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "platform": "shopee",
        "keyword": keyword,
        "sort": "relevancy",
        "page": 1,
        "pos": pos,
        "collected_at": CAPTURED,
        "platform_item_id": f"9{pos:03d}",
        "platform_shop_id": f"5{pos:03d}",
        "title": f"Nước rửa chén {BRAND} hương chanh 750ml",
        "price": Decimal("50000"),
        "sold_monthly": Decimal("10"),
        "shop_type": "other",
        "brand": BRAND,
        "collector": "extension",
        "extra": {"is_ad": False, "category_path": ["300001", "300002", "300003"]},
        "created_at": CAPTURED + timedelta(minutes=5),
    }
    values.update(over)
    return MarketListingSnapshot(**values)


def _day_cards(keyword: str = KW_A, start: int = 1) -> list[MarketListingSnapshot]:
    """A brand store and two distributors (one group), another brand, an ad, a no-path card."""
    return [
        _card(keyword, start, shop_type="official", price=Decimal("52000")),
        _card(keyword, start + 1, price=Decimal("48000")),
        _card(keyword, start + 2, title=f"NƯỚC RỬA CHÉN {BRAND.upper()} HƯƠNG CHANH 750 ML"),
        _card(keyword, start + 3, brand="Brand Khác", title="Nước rửa chén Brand Khác 500ml"),
        _card(keyword, start + 4, extra={"is_ad": True, "category_path": ["300003"]}),
        _card(keyword, start + 5, brand="B9", title="Nước rửa B9 1l", extra={"is_ad": False}),
    ]


async def _add(session, cards: list[MarketListingSnapshot]) -> None:
    session.add_all(cards)
    await session.flush()


async def _gold(session) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for model in GOLD_MODELS:
        stmt = select(model).execution_options(populate_existing=True)
        rows = (await session.execute(stmt)).scalars().all()
        cols = [c.key for c in model.__table__.columns if c.key not in ("id", "built_at")]
        out[model.__tablename__] = sorted(
            ({c: getattr(r, c) for c in cols} for r in rows),
            key=lambda d: json.dumps(d, default=str),
        )
    return out


async def _count(session, model) -> int:
    return int((await session.execute(select(func.count()).select_from(model))).scalar_one())


async def _run(session, shop) -> dict[str, Any]:
    ctx = shop_chain.new_context(shop.id, "shopee", mode=shop_chain.MODE_CATCHUP)
    ctx = await shop_chain.run_step("market", _SessionFactory(session), ctx, now=NOW)
    return ctx


# =========================================================================== order


def test_the_market_step_runs_after_measurement_and_before_record():
    steps = shop_chain.STEPS
    assert steps.index("market") == steps.index("measurement") + 1
    assert steps.index("record") == steps.index("market") + 1
    assert set(shop_chain.STEP_FNS) == set(steps)


# =========================================================================== A4: skip, rerun


async def test_the_step_skips_with_no_market_input_and_writes_nothing(session, caplog):
    shop = await _shop(session)
    await _seed(session, shop, KW_A)
    caplog.set_level(logging.INFO)
    ctx = await _run(session, shop)
    assert ctx["market"]["skipped"] is True and ctx["market"]["days"] == []
    for model in GOLD_MODELS:
        assert await _count(session, model) == 0
    assert any(r.getMessage().startswith("shop_chain_market_skipped") for r in caplog.records)


async def test_a_new_day_is_built_then_a_rerun_writes_no_row_and_changes_no_value(session):
    shop = await _shop(session)
    await _seed(session, shop, KW_A)
    await _add(session, _day_cards())
    ctx = await _run(session, shop)
    assert ctx["market"]["skipped"] is False and ctx["market"]["days"] == [DAY.isoformat()]
    assert isinstance(ctx["market"]["seconds"], float)
    first = await _gold(session)
    built = {
        m.__tablename__: sorted((await session.execute(select(m.built_at))).scalars().all())
        for m in GOLD_MODELS
    }

    rerun = await _run(session, shop)
    assert rerun["market"]["skipped"] is True
    assert await _gold(session) == first
    for model in GOLD_MODELS:
        stamps = sorted((await session.execute(select(model.built_at))).scalars().all())
        assert stamps == built[model.__tablename__]


async def test_the_gold_rows_hold_products_not_listings(session):
    shop = await _shop(session)
    await _seed(session, shop, KW_A)
    await _add(session, _day_cards())
    await _run(session, shop)
    gold = await _gold(session)
    (demand,) = gold["market_keyword_demand"]
    assert demand["keyword"] == KW_A and demand["day"] == DAY
    assert demand["listing_count"] == 5  # the ad card is not the market
    assert demand["group_count"] == 3
    assert demand["seller_count"] == 5
    groups = {(g["brand"], g["net_size"]): g for g in gold["market_product_groups"]}
    store = groups[(BRAND, "750ml")]
    assert store["seller_count"] == 3
    assert sorted(s["shop_type"] for s in store["sellers"]) == ["official", "other", "other"]
    (band,) = gold["market_category_bands"]
    assert band["category_leaf"] == "300003"
    assert band["group_count"] == 2  # the B9 group has no path: left out, never guessed


async def test_new_rows_later_the_same_day_rebuild_it_in_place(session):
    shop = await _shop(session)
    await _seed(session, shop, KW_A)
    await _add(session, _day_cards())
    await _run(session, shop)
    later = _card(
        KW_A,
        30,
        brand="Brand Mới",
        title="Nước rửa chén Brand Mới 500ml",
        collected_at=CAPTURED + timedelta(hours=1),
        created_at=CAPTURED + timedelta(hours=1, minutes=5),
    )
    await _add(session, [later])
    ctx = await _run(session, shop)
    assert ctx["market"]["days"] == [DAY.isoformat()]
    assert await _count(session, MarketKeywordDemand) == 1
    (demand,) = (await _gold(session))["market_keyword_demand"]
    assert demand["group_count"] == 4


async def test_a_listing_of_another_shops_keyword_does_not_trigger_this_shop(session):
    shop = await _shop(session)
    await _seed(session, shop, KW_A)
    await _add(session, _day_cards(KW_B))
    ctx = await _run(session, shop)
    assert ctx["market"]["skipped"] is True


async def test_tiktok_shops_have_no_market_step(session):
    _, shop = await make_tenant(session, platform="tiktok")
    ctx = shop_chain.new_context(shop.id, "tiktok", mode=shop_chain.MODE_CATCHUP)
    ctx = await shop_chain.run_step("market", _SessionFactory(session), ctx, now=NOW)
    assert "market" not in ctx


# =========================================================================== A3: two shops


async def test_two_shops_runs_give_identical_rows_with_no_duplicates(session):
    shop_a, shop_b = await _shop(session), await _shop(session)
    await _seed(session, shop_a, KW_A)
    await _seed(session, shop_b, KW_B)
    await _add(session, [*_day_cards(KW_A), *_day_cards(KW_B, start=11)])

    await _run(session, shop_a)
    by_a = await _gold(session)
    assert {d["keyword"] for d in by_a["market_keyword_demand"]} == {KW_A, KW_B}
    assert (await _run(session, shop_b))["market"]["skipped"] is True  # A built the whole day

    for model in GOLD_MODELS:  # the other order, from an empty gold
        await session.execute(model.__table__.delete())
    await _run(session, shop_b)
    assert await _gold(session) == by_a
    assert await _count(session, MarketKeywordDemand) == 2


async def test_a_group_seen_under_two_keywords_is_one_row_with_both(session):
    shop = await _shop(session)
    await _seed(session, shop, KW_A)
    same_item = _card(KW_B, 1, shop_type="official", price=Decimal("52000"))
    await _add(session, [*_day_cards(KW_A), same_item])
    await _run(session, shop)
    groups = (await _gold(session))["market_product_groups"]
    store = next(g for g in groups if (g["brand"], g["net_size"]) == (BRAND, "750ml"))
    assert store["keywords"] == sorted([KW_A, KW_B])
    assert store["seller_count"] == 3  # the store's item under KW_B is the same listing


# =========================================================================== A6: t2 F1


async def test_a_repost_keeps_the_stored_extra_keys_and_new_values_update_them(session):
    from tests.domains.market_forecast.test_shopee_market_search import _body
    from tests.domains.market_forecast.test_shopee_market_search import _card as _post
    from tests.domains.market_forecast.test_shopee_market_search import _seed as _post_seed
    from tests.unit.test_shopee_file_datasets import _ingest
    from tests.unit.test_shopee_file_datasets import _shop as _consented_shop

    shop = await _consented_shop(session)
    await _post_seed(session, shop)
    full = _post(
        1,
        1000,
        shop_type="official",
        seller_flag="OFFICIAL_SHOP",
        category_path=["300001", "300002", "300003"],
    )
    await _ingest(session, shop, "market_search", _body([full]))
    await _ingest(session, shop, "market_search", _body([_post(1, 1001)]))
    stmt = select(MarketListingSnapshot).execution_options(populate_existing=True)
    (row,) = (await session.execute(stmt)).scalars().all()
    assert row.price == Decimal("1001")
    assert row.extra["seller_flag"] == "OFFICIAL_SHOP"
    assert row.extra["category_path"] == ["300001", "300002", "300003"]

    newer = _post(1, 1002, shop_type="other", seller_flag="PREFERRED_PLUS", category_path=["7"])
    await _ingest(session, shop, "market_search", _body([newer]))
    (row,) = (await session.execute(stmt)).scalars().all()
    assert (row.extra["seller_flag"], row.extra["category_path"]) == ("PREFERRED_PLUS", ["7"])


@pytest.fixture(autouse=True)
def _ingest_gate(monkeypatch):
    from juli_backend.services.ingest import market as ingest_market
    from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate

    set_ingest_rate_gate(InMemoryRateGate())
    monkeypatch.setenv(ingest_market.ENV_FLAG, "1")
    monkeypatch.delenv(ingest_market.ENV_SHOPS, raising=False)
    yield
    set_ingest_rate_gate(None)


# =========================================================================== A10: migration 166


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sql(part: str) -> str:
    body = MIGRATION.read_text("utf-8").split(f"def {part}")[1]
    if part == "upgrade":
        body = body.split("def downgrade")[0]
    return " ".join(body.split())


def test_166_chains_on_163_and_the_deferred_tail_follows_it():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module(MIGRATION, "m166")
    assert mig.revision == "166_etl_i3_market_job" and len(mig.revision) <= 32
    assert mig.down_revision == "163_etl_i2_pins_update"
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")


def test_166_sql_is_literal_and_the_three_tables_are_ops_only():
    assert F_STRING.search(MIGRATION.read_text("utf-8")) is None
    up = _sql("upgrade")
    for table in GOLD_TABLES:
        assert f"CREATE TABLE public.{table}" in up
        assert f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY" in up
        assert f"CREATE POLICY {table}_ops_only ON public.{table} FOR ALL TO juli_ops" in up
        assert f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.{table} TO juli_ops" in up
        assert f"REVOKE ALL ON public.{table} FROM juli_app" in up
        assert TABLE_CLASSIFICATION_MAP[("public", table)] == "ops_only"
    assert "TO juli_app" not in up
    assert "shop_id" not in up  # D568: shared listing data, no shop


def test_166_downgrade_drops_exactly_the_three_tables():
    down = _sql("downgrade")
    for table in GOLD_TABLES:
        assert f"DROP TABLE IF EXISTS public.{table}" in down
    assert down.count("DROP TABLE") == 3
    assert "market_listing_snapshots" not in down


def test_166_table_comments_are_the_models_comments():
    source = " ".join(MIGRATION.read_text("utf-8").split())
    for model in GOLD_MODELS:
        comment = model.__table__.comment
        assert comment and comment.startswith("grain: "), model.__tablename__
        expected = f"COMMENT ON TABLE public.{model.__tablename__} IS '{comment}'"
        assert expected in source.replace('" "', ""), model.__tablename__
        assert "shop_id" not in model.__table__.columns


def test_the_additive_gate_accepts_166():
    sys.path.insert(0, str(REPO / "infra/scripts"))
    from migration_additive_gate import evaluate_migration_paths

    result = evaluate_migration_paths([MIGRATION])
    assert [finding.render() for finding in result.findings] == []
    assert result.accepted is True


# =========================================================================== A9: registry, readers


def test_registry_rows_read_the_three_gold_tables():
    rows = registry.MARKET_GOLD_SOURCES
    by_table = {m.__tablename__: m for m in GOLD_MODELS}
    assert {spec.dataset for spec in rows.values()} == set(GOLD_TABLES)
    for metric_id, spec in rows.items():
        assert spec.field in by_table[spec.dataset].__table__.columns, metric_id
        assert spec.available_on == frozenset({registry.Platform.shopee}), metric_id
        assert metric_id not in registry.METRICS  # declared, not shown: no consumer yet


def test_only_the_known_readers_name_the_gold_tables():
    """G-LINKED: the writer, the models, the migration, the registry and the one reader (SCA-U1
    dedupe by gold group, D671 Q1) name them; a new reader is added here on purpose."""
    allowed = {
        WRITER,
        "backend/src/juli_backend/features/market/models/market.py",
        "backend/src/juli_backend/database/migrations/versions/166_etl_i3_market_job.py",
        "backend/src/juli_backend/database/tenant_scoped_tables.py",
        "backend/src/juli_backend/services/metrics/registry.py",
        "backend/src/juli_backend/features/market/repositories/gold_groups.py",
    }
    found = set()
    for path in (REPO / "backend/src").rglob("*.py"):
        text = path.read_text("utf-8")
        if any(t in text for t in GOLD_TABLES):
            found.add(str(path.relative_to(REPO)))
    assert found == allowed


def test_the_facade_is_the_door_to_the_writer():
    assert market.market_gold.run_for_keywords
    assert market.MarketProductGroup is MarketProductGroup


# =========================================================================== A3: writer map


def test_each_gold_table_has_one_writer_in_the_writer_map():
    data = json.loads((REPO / "docs/architecture/generated/architecture.json").read_text("utf-8"))
    for table in GOLD_TABLES:
        assert data["table_access"][table]["writer_files"] == [WRITER], table
        assert table not in data["checks"]["tables_with_multiple_writers"]


# =========================================================================== A5: D582


def test_the_roles_upward_import_is_listed_once_with_its_d582_note():
    lines = (REPO / ".importlinter.layers.ini").read_text("utf-8").splitlines()
    edge = "juli_backend.services.ingest.gateway -> juli_backend.services.shop_keywords.roles"
    at = [i for i, line in enumerate(lines) if line.strip() == edge]
    assert len(at) == 1
    assert "D582" in lines[at[0] - 1]
    gateway = (REPO / "backend/src/juli_backend/services/ingest/gateway.py").read_text("utf-8")
    before = gateway.split("from juli_backend.services.shop_keywords import roles")[0]
    assert "D582" in "\n".join(before.splitlines()[-4:])


def test_the_baselines_are_not_raised():
    ratchet = (REPO / "tests/unit/test_r3_layers_ratchet.py").read_text("utf-8")
    linter = (REPO / "tests/unit/test_r3_import_linter_wrapper.py").read_text("utf-8")
    found = {
        name: re.search(rf"^{name} = (\d+)\b", text, re.M)
        for name, text in (
            ("BASELINE_IMPORTS", ratchet),
            ("BASELINE_PAIRS", ratchet),
            ("BASELINE_IGNORES", linter),
        )
    }
    values = {name: int(m.group(1)) if m else None for name, m in found.items()}
    # shrink-only: t3 adds no upward import; another batch may lower them. 417: w4-sca's one
    # owner-approved upward import (Q254), merged after this test was written
    assert values["BASELINE_IMPORTS"] is not None and values["BASELINE_IMPORTS"] <= 417
    assert values["BASELINE_PAIRS"] is not None and values["BASELINE_PAIRS"] <= 31
    assert values["BASELINE_IGNORES"] is not None and values["BASELINE_IGNORES"] <= 307


# =========================================================================== verify F3: chunks


async def test_a_large_day_lands_in_chunks_of_200_rows_with_every_key(session):
    from sqlalchemy import event

    shop = await _shop(session)
    await _seed(session, shop, KW_A)
    cards = [
        _card(KW_A, pos, brand=f"Brand {pos:03d}", title=f"Nước rửa chén Brand {pos:03d} 500ml")
        for pos in range(1, 451)
    ]
    await _add(session, cards)
    statements: list[str] = []
    engine = session.get_bind()

    def spy(conn, cursor, statement, params, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO MARKET_PRODUCT_GROUPS"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", spy)
    try:
        await _run(session, shop)
    finally:
        event.remove(engine, "before_cursor_execute", spy)
    assert len(statements) == 3  # 200 + 200 + 50
    stored = set((await session.execute(select(MarketProductGroup.group_key))).scalars())
    expected = {
        g.group_key
        for g in market.market_groups.build_groups([market.market_gold._listing(c) for c in cards])
    }
    assert stored == expected and len(stored) == 450
