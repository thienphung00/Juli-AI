"""P100 S2-A: the synthetic "Dữ liệu mẫu" shop generator, its safety rules and its path through
the real gateway -> materialize -> Shopee analytics read model (SQLite; the Postgres run is
``tests/integration/test_sample_shop_postgres.py``)."""

from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.models.models import Shop
from juli_backend.models.shopee_metrics import (
    RESIDUAL_ITEM,
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
)
from juli_backend.services.ingest.gateway import validate_rows
from juli_backend.services.ingest.mapping import dataset_spec
from juli_backend.services.ingest.schemas import IngestBody
from juli_backend.services.shopee_analytics import queries
from scripts.sample_shop import loader
from scripts.sample_shop.catalog import (
    SAMPLE_SHOPEE_SHOP_ID,
    SAMPLE_SHOPEE_SHOP_ID_MAX,
    SAMPLE_SHOPEE_SHOP_ID_MIN,
)
from scripts.sample_shop.generator import DAYS, generate
from tests.support import public_repo_names

#: every test loads the whole 30-day synthetic shop; under -n 4 on a loaded machine that passes the
#: global 30 s (pytest.ini). A per-test budget, not shared state (b9 tb4); assertions unchanged.
pytestmark = pytest.mark.timeout(180)

END = date(2026, 11, 10)
NOW = datetime(2026, 11, 11, 3, 0)  # naive UTC = 10:00 GMT+7 the day after END
CLIENT_SHOP_A = uuid.UUID("2b1da87b-d0a8-46a6-b3c6-2132be0b5f4f")
SANDBOX = uuid.UUID("1862f13b-de2c-4fae-a4ad-70298cead913")


@pytest.fixture(scope="module")
def sample():
    return generate(END)


def _rows(sample, dataset: str, order_type: str | None = None) -> list[dict]:
    return [
        r
        for p in sample.posts
        if p.dataset == dataset and (order_type is None or p.body.get("order_type") == order_type)
        for r in p.body["rows"]
    ]


def _days(rows: list[dict]) -> set[date]:
    return {date.fromisoformat(r["date"]) for r in rows}


EXPECTED_DAYS = {END - timedelta(days=i) for i in range(DAYS)}


# ======================================================================== generator


def test_the_same_end_date_gives_byte_identical_posts():
    first = json.dumps([(p.dataset, p.body) for p in generate(END).posts], sort_keys=True)
    second = json.dumps([(p.dataset, p.body) for p in generate(END).posts], sort_keys=True)
    assert first == second


def test_thirty_days_end_on_the_end_date_and_every_day_is_present(sample):
    assert DAYS == 30 and sample.end_date == END and sample.start_date == END - timedelta(days=29)
    for dataset, order_type in (
        ("shop_overview", "confirmed"),
        ("shop_traffic", None),
        ("traffic_overview", "confirmed"),
        ("traffic_overview", "placed"),
        ("item_traffic_sources", "confirmed"),
        ("ads_campaign_daily", "placed"),
    ):
        assert _days(_rows(sample, dataset, order_type)) == EXPECTED_DAYS, dataset
    lines = {date.fromisoformat(r["ordered_at"][:10]) for r in _rows(sample, "order_lines")}
    assert lines == EXPECTED_DAYS
    per_item = defaultdict(set)
    for r in _rows(sample, "item_traffic_sources"):
        per_item[r["item_id"]].add(date.fromisoformat(r["date"]))
    assert len(per_item) == 6 and all(d == EXPECTED_DAYS for d in per_item.values())
    for campaign in {r["campaign_id"] for r in _rows(sample, "ads_campaign_daily")}:
        days = {
            date.fromisoformat(r["date"])
            for r in _rows(sample, "ads_campaign_daily")
            if r["campaign_id"] == campaign
        }
        assert days == EXPECTED_DAYS


def test_every_post_passes_the_gateways_own_validation(sample):
    for post in sample.posts:
        spec = dataset_spec("shopee", post.dataset)
        assert spec is not None
        validate_rows(spec, IngestBody.model_validate(post.body), NOW)


def test_six_products_with_one_to_three_variations_and_a_running_two_tier_combo(sample):
    # the catalogue is read three times (start, title change, end): count each variation once
    catalog = list(
        {(r["item_id"], r.get("variation_id")): r for r in _rows(sample, "item_catalog")}.values()
    )
    items = {r["item_id"] for r in catalog}
    assert len(items) == 6
    for item in items:
        assert 1 <= len([r for r in catalog if r["item_id"] == item and r.get("variation_id")]) <= 3
    promos = [r for r in _rows(sample, "promotions") if r["promo_type"] != "Voucher"]
    assert len(promos) == 1 and promos[0]["promo_type"] == "Combo Khuyến Mãi"
    assert promos[0]["extra"]["tier_count"] == 2
    assert datetime.fromisoformat(promos[0]["ends_at"]).date() > END  # still running


def test_product_figures_never_exceed_the_shops_on_any_day(sample):
    shop = {date.fromisoformat(r["date"]): r for r in _rows(sample, "shop_overview")}
    by_day = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    for r in _rows(sample, "item_traffic_sources"):
        if r["l2"] != "total":
            continue
        day = date.fromisoformat(r["date"])
        for field in ("orders", "sales", "product_clicks"):
            by_day[(day, r["item_id"])][r["l1"]][field] += r[field]
    streams = {
        (date.fromisoformat(r["date"]), r["source"]): r
        for r in _rows(sample, "traffic_overview", "confirmed")
        if "sub_source" not in r
    }
    l1 = {
        "product_card": "psd_label_product_card",
        "video": "psd_label_seller_video",
        "affiliate": "psd_label_affiliate",
    }
    for (day, _item), per_stream in by_day.items():
        assert sum(s["orders"] for s in per_stream.values()) <= shop[day]["orders"]
        assert sum(s["sales"] for s in per_stream.values()) <= shop[day]["sales"]
        assert sum(s["product_clicks"] for s in per_stream.values()) <= shop[day]["product_clicks"]
        for stream, s in per_stream.items():
            top = streams[(day, l1[stream])]
            assert s["orders"] <= top["orders"] and s["sales"] <= top["sales"]


def test_order_lines_traffic_and_overview_agree_on_orders_and_gmv(sample):
    lines = defaultdict(lambda: {"gmv": 0, "orders": set()})
    for r in _rows(sample, "order_lines"):
        day = date.fromisoformat(r["ordered_at"][:10])
        lines[day]["gmv"] += r["deal_price"] * r["qty"]
        lines[day]["orders"].add(r["order_ref"])
    streams = defaultdict(lambda: {"sales": 0, "orders": 0})
    for r in _rows(sample, "traffic_overview", "confirmed"):
        if "sub_source" not in r:
            day = date.fromisoformat(r["date"])
            streams[day]["sales"] += r["sales"]
            streams[day]["orders"] += r["orders"]
    for r in _rows(sample, "shop_overview"):
        day = date.fromisoformat(r["date"])
        assert r["sales"] == lines[day]["gmv"] == streams[day]["sales"]
        assert r["orders"] == len(lines[day]["orders"]) == streams[day]["orders"]
        assert r["sales_per_order"] == round(r["sales"] / r["orders"])


def test_ads_campaigns_add_up_to_the_shop_ads_row_and_roas_is_sane(sample):
    shop = {date.fromisoformat(r["date"]): r for r in _rows(sample, "traffic_overview", "placed")}
    sums = defaultdict(lambda: defaultdict(int))
    for r in _rows(sample, "ads_campaign_daily"):
        day = date.fromisoformat(r["date"])
        for field, key in (
            ("cost", "ads_expense"),
            ("broad_gmv", "sales"),
            ("broad_order", "orders"),
        ):
            sums[day][key] += r[field]
        assert 3.0 <= r["broad_roi"] <= 12.0
    for day, row in shop.items():
        for key in ("ads_expense", "sales", "orders"):
            assert row[key] == sums[day][key]
        assert 3.0 <= row["sales"] / row["ads_expense"] <= 12.0
    period = _rows(sample, "ads_campaign_period")
    assert sum(r["ads_expense"] for r in period) == sum(r["ads_expense"] for r in shop.values())


def test_the_ads_report_carries_doanh_so_truc_tiep_per_product(sample):
    """P100 S2-D3 (prod check 2026-11-13): Seller Centre's ads report has "Doanh số trực tiếp" per
    product row; without it every product read "Quảng cáo 0đ" and ROAS thực tế 0,0 while Tổng
    quan said 35 % of GMV came from ads."""
    period = _rows(sample, "ads_campaign_period")
    assert period
    for r in period:
        assert 0 < r["direct_sales"] <= r["sales"], r
        assert 0 <= r["direct_conversions"] <= r["conversions"], r
        assert r["direct_roas"] == round(r["direct_sales"] / r["ads_expense"], 2), r
    # the daily campaign rows and the period report use the same direct share
    daily_direct = sum(r["direct_gmv"] for r in _rows(sample, "ads_campaign_daily"))
    period_direct = sum(r["direct_sales"] for r in period)
    assert abs(period_direct - daily_direct) <= len(period) + 30


def test_every_product_has_a_cover_image_url_the_demo_app_serves(sample):
    """P100 S2-D3: a cover is a real image URL (a web public file), not a bare id. That the files
    exist is checked by the demo's vitest `sample-shop-covers.test.ts` (contracts/parity)."""
    from scripts.sample_shop.catalog import PRODUCTS

    covers = {r["item_id"]: r["image"] for r in _rows(sample, "item_snapshot") if r.get("image")}
    assert set(covers) == {p.item_id for p in PRODUCTS}
    for item, url in covers.items():
        assert url.startswith("/sample-shop/") and url.endswith(".svg"), (item, url)


def test_units_and_shapes_follow_what_the_connector_posts(sample):
    shop = _rows(sample, "shop_overview")
    for r in shop:
        assert isinstance(r["sales"], int) and 0 < r["conversion_rate"] <= 1
        assert 60_000 <= r["sales_per_order"] <= 450_000  # VND, not thousands
    assert 80_000 <= sum(r["sales"] for r in shop) / sum(r["orders"] for r in shop) <= 280_000
    for r in _rows(sample, "item_traffic_sources"):
        if r["l1"] == "product_card" and r["l2"] == "total":
            assert r["product_impressions"] >= r["product_clicks"] >= r["orders"]
    day_views = defaultdict(int)
    for r in _rows(sample, "item_traffic_sources"):
        if r["l2"] == "total":
            day_views[(r["item_id"], r["date"])] += r["product_impressions"]
    assert all(300 <= v <= 2_000 for v in day_views.values())
    for r in _rows(sample, "traffic_overview", "confirmed"):
        if "ctr" in r:
            assert 0 < r["ctr"] < 1  # a fraction, never a percentage
    assert set(sample.costs) and all(c > 0 for c in sample.costs.values())


def test_no_real_shop_name_or_id_is_in_the_data(sample):
    text = json.dumps([(p.dataset, p.body) for p in sample.posts], ensure_ascii=False).casefold()
    assert not re.search(r"1862f13b|2b1da87b", text)
    assert not public_repo_names.has_hit(text, public_repo_names.load_hashes())


# ======================================================================== safety


def test_the_reserved_range_is_twelve_digits_above_any_real_shopee_id():
    assert SAMPLE_SHOPEE_SHOP_ID_MIN <= SAMPLE_SHOPEE_SHOP_ID <= SAMPLE_SHOPEE_SHOP_ID_MAX
    assert SAMPLE_SHOPEE_SHOP_ID_MIN > 9_999_999_999


@pytest.mark.parametrize("shop_id", [CLIENT_SHOP_A, SANDBOX])
def test_client_shop_a_and_the_sandbox_shop_are_refused_by_id(shop_id):
    with pytest.raises(loader.SampleShopRefused, match="never written"):
        loader.check_target(
            shop_id,
            platform="shopee",
            shopee_shop_id=str(SAMPLE_SHOPEE_SHOP_ID),
            has_credentials=False,
        )


@pytest.mark.parametrize(
    ("platform", "shopee_id", "creds", "why"),
    [
        ("tiktok", str(SAMPLE_SHOPEE_SHOP_ID), False, "not a Shopee"),
        ("shopee", "123456789", False, "outside the reserved"),
        ("shopee", None, False, "outside the reserved"),
        ("shopee", str(SAMPLE_SHOPEE_SHOP_ID), True, "holds a credential"),
    ],
)
def test_a_shop_the_loader_did_not_create_is_refused(platform, shopee_id, creds, why):
    with pytest.raises(loader.SampleShopRefused, match=why):
        loader.check_target(
            uuid.uuid4(), platform=platform, shopee_shop_id=shopee_id, has_credentials=creds
        )
    loader.check_target(
        uuid.uuid4(),
        platform="shopee",
        shopee_shop_id=str(SAMPLE_SHOPEE_SHOP_ID),
        has_credentials=False,
    )


def test_a_remote_database_host_needs_the_explicit_flag():
    loader.require_local("postgresql://u:p@127.0.0.1/db", False)
    loader.require_local("postgresql://u:p@localhost/db", False)
    with pytest.raises(loader.SampleShopRefused, match="refusing database host"):
        loader.require_local("postgresql://u:p@db.example.supabase.co/postgres", False)
    loader.require_local("postgresql://u:p@db.example.supabase.co/postgres", True)


def test_the_cli_refuses_a_remote_database_and_writes_nothing(capsys):
    code = loader.main(
        ["--end-date", "2026-11-10", "--database-url", "postgresql://u:p@db.example.com/postgres"]
    )
    assert code == 2 and "refusing database host" in capsys.readouterr().out


def test_dry_run_writes_one_jsonl_file_per_dataset(tmp_path, capsys):
    out = tmp_path / "sample"
    assert loader.main(["--end-date", "2026-11-10", "--dry-run", "--out", str(out)]) == 0
    names = {p.stem for p in out.glob("*.jsonl")}
    assert {
        "order_lines",
        "order_income",
        "shop_overview",
        "item_catalog",
        "promotions",
        "ads_campaign_daily",
        "item_traffic_sources",
        "traffic_overview",
    } <= names
    first = json.loads((out / "shop_overview.jsonl").read_text().splitlines()[0])
    assert first["period"]["end"] == "2026-11-10" and len(first["rows"]) == 30
    assert (out / "shop_inputs_sku_cost.json").exists()


# ================================================== gateway -> materialize -> read model


async def _load_sample(engine, sample):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return factory, await loader.load(factory, sample, now=NOW)


async def _load(engine):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return factory, await loader.load(factory, generate(END), now=NOW)


async def test_loaded_shop_renders_thirty_days_with_product_within_shop_and_known_profit(engine):
    factory, report = await _load(engine)
    assert report.created and report.days_materialized == DAYS
    async with factory() as session:
        shop = await session.get(Shop, report.shop_id)
        assert shop is not None
        assert (shop.platform, shop.shop_name, shop.shopee_shop_id) == (
            "shopee",
            "Dữ liệu mẫu",
            str(SAMPLE_SHOPEE_SHOP_ID),
        )
        body = await queries.overview(session, report.shop_id, period="30d")
        assert body["data"]["shop_totals"] == {"basis": "daily", "days_covered": 30}
        assert body["data"]["traffic"]["days_covered"] == 30
        sm = body["shop_metrics"]
        assert sm["read_from"] == "tables" and sm["profit"] is not None
        assert sm["profit_is_partial"] is False and sm["margin_pct"] > 0
        assert 3 <= sm["ads_roas_placed"] <= 12
        assert body["flows"]["adds_up"] is True

        days = (
            (
                await session.execute(
                    select(ShopeeShopMetricsDaily).where(
                        ShopeeShopMetricsDaily.shop_id == report.shop_id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(days) == 30 and all(d.complete for d in days)
        assert all(d.profit is not None for d in days)
        shop_gmv = {d.day: d.gmv for d in days}
        products = (
            (
                await session.execute(
                    select(ShopeeProductMetricsDaily).where(
                        ShopeeProductMetricsDaily.shop_id == report.shop_id,
                        ShopeeProductMetricsDaily.item_id != RESIDUAL_ITEM,
                    )
                )
            )
            .scalars()
            .all()
        )
        per_day: dict[date, Decimal] = defaultdict(Decimal)
        for p in products:
            per_day[p.day] += p.gmv
            assert p.profit is not None
        assert set(per_day) == set(shop_gmv)
        assert all(per_day[d] <= shop_gmv[d] for d in per_day)

        matrix = await queries.matrix(session, report.shop_id, period="30d")
        assert len(matrix["products"]) == 6
        assert all(p["profit"]["profit"] is not None for p in matrix["products"])
        page = await queries.product_page(
            session, report.shop_id, matrix["products"][0]["product_id"], period="30d"
        )
        assert page["header"]["title"] and page["kpi_by_period"]["7d"]["gmv"]["value"]
        critical = await queries.critical(session, report.shop_id, period="30d")
        assert critical["items"]


async def test_the_screens_hide_the_comparison_when_there_is_no_earlier_period(engine):
    factory, report = await _load(engine)
    async with factory() as session:
        body = await queries.overview(session, report.shop_id, period="30d")
    assert [w["code"] for w in body["warnings"]] == ["previous_period_thin"]
    assert body["kpi_strip"]["gmv"]["previous"] is None
    assert body["kpi_strip"]["gmv"]["change_pct"] is None


async def _pack_rules(factory, shop_id) -> dict[str, int]:
    """The pack_count rules the profit read model sees (the same read it uses)."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.shopee_analytics.loaders import RULE_KEYS_READ, ShopRulesReadRepo
    from juli_backend.services.shopee_analytics.rules_view import RuleRow, read_rules

    async with factory() as session:
        async with with_shop_scope(session, shop_id):
            rows = await ShopRulesReadRepo(session).current(shop_id, RULE_KEYS_READ)
    return {
        k: int(v)
        for k, v in read_rules(
            RuleRow(r.rule_key, r.scope_ref, r.value) for r in rows
        ).pack_count.items()
    }


def _pack_unknown_scopes() -> set[str]:
    """Scopes the engine reads as pack-unknown (D488), found from the catalogue names alone."""
    from juli_backend.services.sample_shop.catalog import PRODUCTS
    from juli_backend.services.shopee_profit.pack import line_pack_unknown

    return {
        f"{p.item_id}:{v.model_id}"
        for p in PRODUCTS
        for v in p.variations
        if line_pack_unknown(v.name, [w.name for w in p.variations])
    }


def test_the_seed_sets_a_pack_count_for_every_variation_whose_pack_the_name_cannot_tell(sample):
    unknown = _pack_unknown_scopes()
    assert len(unknown) == 4  # two single-bottle and two single-box variations next to a pack
    assert set(sample.pack_counts) == unknown
    assert all(count == 1 for count in sample.pack_counts.values())
    assert set(sample.pack_counts) <= set(sample.costs)


async def test_the_load_writes_the_pack_rules_the_cost_editor_would(engine):
    factory, report = await _load(engine)
    expected = {s: 1 for s in _pack_unknown_scopes()}
    assert await _pack_rules(factory, report.shop_id) == expected
    second = await loader.load(factory, generate(END), now=NOW)
    assert await _pack_rules(factory, second.shop_id) == expected


async def test_the_pack_rows_change_the_profit_and_leave_no_variation_pack_unknown(engine):
    """t3: without the seeded pack rows the pack-unknown variations are costed on the assumed
    share (the G3 gap); with them every line is unit cost x pack, the pre-G3 profit. The pre-G3
    code cannot run here, so (c) is asserted as its invariant: no variation resolves unknown."""
    from juli_backend.services.sample_shop.catalog import PRODUCTS
    from juli_backend.services.shopee_analytics.rules_view import ProfitRules
    from juli_backend.services.shopee_recommendations.unit_cost import (
        SOURCE_UNKNOWN,
        unit_cost,
    )

    async def profit(factory, shop_id) -> Decimal:
        async with factory() as session:
            body = await queries.overview(session, shop_id, period="7d")
        return Decimal(str(body["shop_metrics"]["profit"]))

    without = generate(END)
    without.pack_counts = {}
    factory, first = await _load_sample(engine, without)
    b = await profit(factory, first.shop_id)
    with_rows = await loader.load(factory, generate(END), now=NOW)
    a = await profit(factory, with_rows.shop_id)
    assert a != b

    rules = ProfitRules()
    for scope, n in generate(END).pack_counts.items():
        rules.pack_count[scope] = n
    for p in PRODUCTS:
        names = [v.name for v in p.variations]
        for v in p.variations:
            uc = unit_cost(rules, p.item_id, v.model_id, variation_name=v.name, sibling_names=names)
            assert uc.pack_source != SOURCE_UNKNOWN
            assert uc.pack_count >= 1


async def test_loading_again_is_idempotent(engine):
    factory, first = await _load(engine)
    async with factory() as session:
        before = await queries.overview(session, first.shop_id, period="30d")
        count_before = await session.scalar(
            select(func.count()).select_from(ShopeeProductMetricsDaily)
        )
    second = await loader.load(factory, generate(END), now=NOW)
    assert second.shop_id == first.shop_id and not second.created
    # a reload replaces the generated data (raw payloads included): its posts land as a fresh load
    assert second.outcome == first.outcome
    async with factory() as session:
        after = await queries.overview(session, first.shop_id, period="30d")
        assert await session.scalar(select(func.count()).select_from(Shop)) == 1
        assert (
            await session.scalar(select(func.count()).select_from(ShopeeProductMetricsDaily))
            == count_before
        )
    assert after["shop_metrics"]["gmv"] == before["shop_metrics"]["gmv"]
    assert after["shop_metrics"]["profit"] == before["shop_metrics"]["profit"]


async def test_an_existing_shop_that_is_not_a_sample_shop_is_never_written(engine, tenant):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    other = await _shop_with_shopee_id(factory, "123456789")
    with pytest.raises(loader.SampleShopRefused, match="outside the reserved"):
        await loader.load(factory, generate(END), shop_id=other, now=NOW)
    for forbidden in (CLIENT_SHOP_A, SANDBOX):
        with pytest.raises(loader.SampleShopRefused, match="never written"):
            await loader.load(factory, generate(END), shop_id=forbidden, now=NOW)


async def test_a_future_end_date_is_refused_before_anything_is_written(engine):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    with pytest.raises(loader.SampleShopRefused, match="future"):
        await loader.load(factory, generate(date(2026, 11, 20)), now=NOW)
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(Shop)) == 0


async def _shop_with_shopee_id(factory, shopee_id: str) -> uuid.UUID:
    from juli_backend.database import User
    from juli_backend.services.ingest import connect_shopee_shop

    async with factory() as session:
        user = User(id=uuid.uuid4(), phone=None)
        session.add(user)
        await session.flush()
        shop = await connect_shopee_shop(
            session, user_id=user.id, shop_name="Cửa hàng khác", shopee_shop_id=shopee_id
        )
        await session.commit()
        return shop.id


# ================================================== Quyết định: the decision-card history


def _post_rows(sample, dataset):
    return [
        (p.body["captured_at"], r)
        for p in sample.posts
        if p.dataset == dataset
        for r in p.body["rows"]
    ]


def test_the_title_changes_in_the_catalogue_reads_old_before_and_new_after(sample):
    change = sample.title_change
    assert change is not None and change.applied_on == END - timedelta(days=5)
    assert len(change.new) <= 100 and change.old != change.new
    names = [
        (at, r["item_name"])
        for at, r in _post_rows(sample, "item_catalog")
        if r["item_id"] == change.item_id and "variation_id" not in r
    ]
    assert [n for _, n in names] == [change.old, change.new, change.new]
    assert names[0][0] < names[1][0] < names[2][0]
    applied = datetime.fromisoformat(names[1][0]).date()
    assert applied == change.applied_on


def test_the_voucher_is_in_the_settings_and_the_results_and_its_window_closed_before_the_end(
    sample,
):
    v = sample.voucher
    assert v is not None and v.ends_on < END - timedelta(days=7)
    settings = _post_rows(sample, "voucher_settings")
    assert [r["current_usage"] for _, r in settings] == [0, v.used_orders]
    assert {r["voucher_id"] for _, r in settings} == {v.voucher_id}
    assert (
        settings[0][1]["min_spend"] == v.min_spend and settings[0][1]["discount_amount"] == v.value
    )
    ((_, result),) = [
        (at, r) for at, r in _post_rows(sample, "promotions") if r["promo_type"] == "Voucher"
    ]
    assert result["orders"] == v.used_orders and result["extra"]["usage_rate"] == round(
        v.usage_rate, 4
    )
    assert result["extra"]["voucher_cost"] == v.cost == v.used_orders * v.value


def test_the_orders_in_the_voucher_window_carry_the_voucher_and_nowhere_else(sample):
    v = sample.voucher
    assert v is not None and 0 < v.used_orders < v.qualifying_orders
    lines = [r for _, r in _post_rows(sample, "order_lines")]

    def day(r):
        return date.fromisoformat(r["ordered_at"][:10])

    in_window = [r for r in lines if v.starts_on < day(r) <= v.ends_on]
    shares = {r["order_ref"]: 0 for r in in_window}
    for r in in_window:
        shares[r["order_ref"]] += r["shop_voucher_share"]
    assert sum(1 for s in shares.values() if s == v.value) >= v.used_orders
    # the minimum is respected: a used voucher sits on an order of at least min_spend
    totals: dict[str, int] = defaultdict(int)
    for r in in_window:
        totals[r["order_ref"]] += r["original_price"] * r["qty"]
    assert all(totals[ref] >= v.min_spend for ref, s in shares.items() if s == v.value)


def test_the_keywords_the_title_audit_is_held_against_are_for_real_products(sample):
    from scripts.sample_shop.catalog import PRODUCTS

    assert sample.keywords and {i for i, _ in sample.keywords} <= {p.item_id for p in PRODUCTS}


async def test_every_decision_tab_has_a_card_after_the_load_and_a_rerun_adds_none(
    engine, monkeypatch
):
    # F11: this fixture's opportunity cards do not clear the band; the test is about something else,
    # so the band gate is switched off here
    monkeypatch.setattr("juli_backend.services.forecast.triggers.clears_band", lambda *a: True)
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.models.card_events import EVENT_IMPACT_FINAL, CardEvent
    from juli_backend.services.shopee_recommendations import service

    factory, first = await _load(engine)
    assert first.decisions is not None and not first.decisions.skipped

    async def cards():
        async with factory() as session:
            async with with_shop_scope(session, first.shop_id):
                out = await service.list_cards(
                    session, first.shop_id, audience="seller", queue="all", now=NOW
                )
                finals = (
                    (
                        await session.execute(
                            select(CardEvent).where(CardEvent.event_type == EVENT_IMPACT_FINAL)
                        )
                    )
                    .scalars()
                    .all()
                )
                return out["cards"], finals

    listed, finals = await cards()
    open_kinds = {c["change_kind"] for c in listed if c["status"] == "sent"}
    assert {"title", "cover_image", "min_spend_voucher"} <= open_kinds
    assert [c["change_kind"] for c in listed if c["status"] == "approved"] == ["cover_image"]
    running = [c for c in listed if c["status"] == "executed"]
    assert [c["change_kind"] for c in running] == ["title"]
    assert running[0]["verification"]["state"] == "verified"
    measured = [c for c in listed if c["status"] == "measured"]
    assert [c["change_kind"] for c in measured] == ["min_spend_voucher"]
    assert len(finals) == 1 and finals[0].payload["impact_pct"] is not None
    again = await loader.load(factory, generate(END), now=NOW)
    assert again.decisions is not None and again.decisions.skipped
    assert len((await cards())[0]) == len(listed)


async def test_the_open_min_spend_voucher_card_measures_its_take_up_and_pays_for_itself(engine):
    """#117(b): with one take-up per shop (#116), the open "Voucher đơn tối thiểu" card reads the
    shop's own take-up (enough past voucher orders, so "measured", not the 40 % prior) and its
    middle Δ lợi nhuận is above 0 -- the sample's margins pay for the discount."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.shopee_recommendations import service

    factory, report = await _load(engine)
    async with factory() as session:
        async with with_shop_scope(session, report.shop_id):
            listed = (
                await service.list_cards(
                    session, report.shop_id, audience="seller", queue="all", now=NOW
                )
            )["cards"]
    (card,) = [
        c for c in listed if c["status"] == "sent" and c["change_kind"] == "min_spend_voucher"
    ]
    (offer,) = card["result"]["option"]["cost"]["offers"]
    assert offer["takeup"]["basis"] == "measured" and 0 < offer["takeup"]["rate"] < 0.4
    assert card["result"]["own"]["delta"]["profit"]["p50"] > 0


# -- P100 S2-G: the decision seeding lives in the backend (no backend import of scripts/) ---------


def test_the_backend_plan_is_the_generators_plan(sample):
    from juli_backend.services.sample_shop.seed import plan_for
    from scripts.sample_shop.decisions import plan_of

    assert plan_for(END) == plan_of(sample)
    assert plan_for(END, days=10).voucher is None


def test_the_backend_never_imports_scripts():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "backend" / "src" / "juli_backend"
    offenders = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if re.search(r"^\s*(from|import)\s+scripts\b", p.read_text(encoding="utf-8"), re.M)
    ]
    assert offenders == []


async def test_seeding_in_one_transaction_after_the_late_reads_makes_the_loaders_cards(
    engine, monkeypatch
):
    """``seed.seed_all`` (one session, the Connector's later reads already in) gives the cards the
    loader's step-by-step run gives: the base of a future in-app "Đặt lại dữ liệu mẫu"."""
    # F11: this fixture's opportunity cards do not clear the band; the test is about something else,
    # so the band gate is switched off here
    monkeypatch.setattr("juli_backend.services.forecast.triggers.clears_band", lambda *a: True)
    from unittest import mock

    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.models.card_events import EVENT_IMPACT_FINAL, CardEvent
    from juli_backend.services.sample_shop.seed import plan_for, seed_all
    from juli_backend.services.shopee_recommendations import service
    from scripts.sample_shop import decisions

    async def late_only(*_args, ingest_late, **_kwargs):
        await ingest_late()
        return decisions.DecisionsReport(skipped=True)

    factory = async_sessionmaker(engine, expire_on_commit=False)
    with mock.patch.object(decisions, "run", late_only):
        report = await loader.load(factory, generate(END), now=NOW)
    async with factory() as session:
        async with with_shop_scope(session, report.shop_id):
            shop = await session.get(Shop, report.shop_id)
            assert shop is not None
            made = await seed_all(
                session, report.shop_id, plan_for(END), user_id=shop.user_id, now=NOW
            )
            await session.commit()
    assert not made.skipped and made.approved == 1 and made.measured == 1
    async with factory() as session:
        async with with_shop_scope(session, report.shop_id):
            listed = (
                await service.list_cards(
                    session, report.shop_id, audience="seller", queue="all", now=NOW
                )
            )["cards"]
            finals = (
                (
                    await session.execute(
                        select(CardEvent).where(CardEvent.event_type == EVENT_IMPACT_FINAL)
                    )
                )
                .scalars()
                .all()
            )
    assert {"title", "cover_image", "min_spend_voucher"} <= {
        c["change_kind"] for c in listed if c["status"] == "sent"
    }
    assert [c["change_kind"] for c in listed if c["status"] == "approved"] == ["cover_image"]
    running = [c for c in listed if c["status"] == "executed"]
    assert [c["change_kind"] for c in running] == ["title"]
    assert running[0]["verification"]["state"] == "verified"
    assert [c["change_kind"] for c in listed if c["status"] == "measured"] == ["min_spend_voucher"]
    assert len(finals) == 1 and finals[0].payload["impact_pct"] is not None


# -- P100 S2-D: the pre-written titles, banners and style profile ---------------------------------


async def test_the_load_seeds_the_card_content_and_every_title_passes_the_live_screen(engine):
    """One style profile, 3 titles per product, a banner per open voucher / cover card -- all
    ``seeded``, no LLM; each stored title passes ``drafts.screen_titles`` against the product's
    facts with its "Chính" keyword ticked; a re-load adds none."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.models.card_content_specs import (
        SOURCE_SEEDED,
        SPEC_BANNER,
        SPEC_STYLE_PROFILE,
        SPEC_TITLE,
        CardContentSpec,
    )
    from juli_backend.services.sample_shop.catalog import KEYWORDS, PRODUCTS
    from juli_backend.services.shopee_builder import drafts
    from juli_backend.services.shopee_builder import service as builder
    from juli_backend.services.shopee_builder.banner import BannerSpec
    from juli_backend.services.shopee_recommendations import store

    factory, first = await _load(engine)
    assert first.decisions is not None and first.decisions.content_specs == 1 + 6 + 3

    async def specs():
        async with factory() as session:
            async with with_shop_scope(session, first.shop_id):
                return (await session.execute(select(CardContentSpec))).scalars().all()

    rows = await specs()
    assert {r.source for r in rows} == {SOURCE_SEEDED} and {r.shop_id for r in rows} == {
        first.shop_id
    }
    assert all(r.llm_call_id is None and len(r.inputs_hash) == 64 for r in rows)
    by_type: dict[str, list[CardContentSpec]] = defaultdict(list)
    for r in rows:
        by_type[r.spec_type].append(r)
    (profile,) = by_type[SPEC_STYLE_PROFILE]
    assert profile.item_id is None and profile.proposal_id is None
    palette = set(profile.spec["palette"])
    assert 3 <= len(palette) <= 5
    assert {c["item_id"] for c in profile.spec["covers_seen"]} == {p.item_id for p in PRODUCTS}

    titles = {r.item_id: r for r in by_type[SPEC_TITLE]}
    assert set(titles) == {p.item_id for p in PRODUCTS}
    kws = {PRODUCTS[i].item_id: kw for i, kw in KEYWORDS}
    async with factory() as session:
        async with with_shop_scope(session, first.shop_id):
            for item_id, row in titles.items():
                _, facts = await builder.draft_facts(
                    session, first.shop_id, item_id, as_of=END, now=NOW
                )
                ticked = [kws[item_id]] if item_id in kws else []
                items = [{"title": c["title"]} for c in row.spec["candidates"]]
                passed, dropped = drafts.screen_titles(items, facts, ticked)
                assert len(passed) == 3, (item_id, dropped)
            open_cards = {
                p.id: c["change_kind"]
                for p, c in await store.list_cards(
                    session, first.shop_id, statuses=["sent", "approved"]
                )
                if c["change_kind"] in ("cover_image", "min_spend_voucher")
            }

    banners = by_type[SPEC_BANNER]
    assert {r.proposal_id for r in banners} == set(open_cards)
    positions = {"ngang": {"top"}, "goc": {"top_left", "top_right"},
                 "the": {"middle_right", "bottom_right"}}  # fmt: skip
    for r in banners:
        assert r.spec["size_px"] == 1200 and len(r.spec["banners"]) <= 3
        for b in r.spec["banners"]:
            assert b["position"] in positions[b["shape"]] and b["colour"] in palette
            assert set(b["sources"]) == set(b["values"])
            assert all(v is not None for v in b["values"].values())
        # S2-E: every seeded banner is one the banner editor opens and saves unchanged
        BannerSpec.model_validate(r.spec)
        if open_cards[r.proposal_id] == "min_spend_voucher":
            (voucher,) = [b for b in r.spec["banners"] if b["kind"] == "voucher"]
            assert voucher["shape"] == "the" and voucher["position"] == "middle_right"
            assert isinstance(voucher["values"]["value"], int)
            assert isinstance(voucher["values"]["min"], int)
            assert all(s["card_id"] == str(r.proposal_id) for s in voucher["sources"].values())

    again = await loader.load(factory, generate(END), now=NOW)
    assert again.decisions is not None and again.decisions.content_specs == 0
    assert len(await specs()) == len(rows)


async def test_the_sample_shop_holds_the_llm_consent_and_a_reload_restores_it(engine):
    """P100 S2-D2: the one live AI title draft passes the LLM gate (``llm_processing``); a shop
    loaded before S2-D2 (``service`` only) gets the grant on its next load."""
    from juli_backend.services.consent import has_consent
    from juli_backend.services.consent.grants import revoke_consent

    factory, first = await _load(engine)
    async with factory() as session:
        for scope in loader.SAMPLE_CONSENT_SCOPES:
            assert await has_consent(session, first.shop_id, scope), scope
        await revoke_consent(session, first.shop_id, "llm_processing", revoked_at=NOW)
        await session.commit()
        assert not await has_consent(session, first.shop_id, "llm_processing")
    again = await loader.load(factory, generate(END), now=NOW)
    assert again.shop_id == first.shop_id and not again.created
    async with factory() as session:
        assert await has_consent(session, first.shop_id, "llm_processing")
        assert await has_consent(session, first.shop_id, "service")


async def test_the_sample_shop_is_tagged_sample_on_create_and_a_rerun_never_retags_a_real_one(
    engine,
):
    """``shops.kind`` defaults to ``'real'``; fleet reads skip only ``sample``/``sandbox`` shops
    (migration 133), so the loader tags its shop on create. A shop tagged anything else is REFUSED
    on the next run and keeps its kind (owner #339 1b: retagging a shop is the spoofing vector,
    and since migration 152 ``juli_app`` cannot UPDATE ``shops.kind`` at all)."""
    factory = async_sessionmaker(engine, expire_on_commit=False)
    shopee_id = str(SAMPLE_SHOPEE_SHOP_ID_MIN)

    async def kind(shop_id: uuid.UUID) -> str | None:
        async with factory() as session:
            return await session.scalar(select(Shop.kind).where(Shop.id == shop_id))

    shop_id, created = await loader.ensure_shop(factory, shopee_id, now=NOW)
    assert created
    assert await kind(shop_id) == loader.SAMPLE_SHOP_KIND == "sample"

    async with factory() as session:
        shop = await session.get(Shop, shop_id)
        assert shop is not None
        shop.kind = "real"
        await session.commit()
    for known in (shop_id, None):
        with pytest.raises(loader.SampleShopRefused) as excinfo:
            await loader.ensure_shop(factory, shopee_id, shop_id=known, now=NOW)
        assert "never retags" in str(excinfo.value)
        assert await kind(shop_id) == "real"


async def test_the_sample_shop_insert_carries_its_kind_and_the_loader_never_updates_shops(engine):
    """Since migration 152 ``juli_app`` may UPDATE only ``shops.is_active`` / ``updated_at``: the
    loader writes ``kind = 'sample'`` in the INSERT itself, and a whole load (create + rerun)
    issues no UPDATE of ``shops``."""
    from sqlalchemy import event

    factory = async_sessionmaker(engine, expire_on_commit=False)
    statements: list[tuple[str, Any]] = []

    def record(_conn, _cursor, statement, parameters, _context, _many):
        statements.append((" ".join(statement.split()), parameters))

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        first = await loader.load(factory, generate(END), now=NOW)
        await loader.load(factory, generate(END), now=NOW)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)

    assert first.created
    inserts = [(s, p) for s, p in statements if s.startswith("INSERT INTO shops ")]
    assert len(inserts) == 1
    assert "kind" in inserts[0][0].split("VALUES")[0]
    assert loader.SAMPLE_SHOP_KIND in tuple(inserts[0][1])
    assert not [s for s, _ in statements if s.startswith("UPDATE shops ")]


async def test_connect_shopee_shop_takes_only_a_real_or_sample_kind(engine):
    from juli_backend.database import User
    from juli_backend.services.ingest import connect_shopee_shop

    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        user = User(id=uuid.uuid4(), phone=None)
        session.add(user)
        await session.flush()
        sample = await connect_shopee_shop(
            session, user_id=user.id, shop_name="Mẫu", shopee_shop_id="990000000001", kind="sample"
        )
        real = await connect_shopee_shop(session, user_id=user.id, shop_name="Thật")
        assert (sample.kind, real.kind) == ("sample", "real")
        with pytest.raises(ValueError) as excinfo:
            await connect_shopee_shop(session, user_id=user.id, shop_name="X", kind="sandbox")
        assert "kind must be one of" in str(excinfo.value)


async def test_the_s2_d2_strategies_evaluate_on_the_sample_shop(engine):
    """P100 S2-D2 (owner option B): the real Tự tạo works on the sample shop's data -- Combo Khuyến
    Mãi, Deal Sốc (Mua kèm / Mua để nhận quà), Dịch vụ hiển thị (a new campaign and an edit of a
    running one, P100 B.15) and Affiliate each give a result, and "Chọn" saves a card."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.sample_shop.catalog import PRODUCTS
    from juli_backend.services.shopee_builder import service as builder
    from juli_backend.services.shopee_recommendations.manual import Actor
    from tests.unit.test_shopee_builder import S

    factory, report = await _load(engine)
    actor = Actor("seller", uuid.uuid4())
    a, b = PRODUCTS[0].item_id, PRODUCTS[1].item_id
    async with factory() as session:
        async with with_shop_scope(session, report.shop_id):
            camps = await builder.ads_campaigns(session, report.shop_id, as_of=END, now=NOW)
            assert camps["campaigns"], "the sample shop has running Dịch vụ hiển thị campaigns"
            key = camps["campaigns"][0]["campaign_key"]
            versions = {
                "combo": {
                    "kind": "combo",
                    "item_ids": [a, b],
                    "discount_type": "pct",
                    "tiers": [{"qty": 2, "value": 5}, {"qty": 3, "value": 8}],
                },
                "add_on": {
                    "kind": "add_on",
                    "main_item_id": a,
                    "addons": [{"item_id": b, "pct": 10}],
                },
                "gift": {
                    "kind": "gift",
                    "gift": {"unit_cost": 5000},
                    "trigger": {"type": "buy_item", "item_id": a},
                },
                "ads_new": {
                    "kind": "ads_new",
                    "campaign": "single",
                    "item_ids": [a],
                    "daily_budget": 100_000,
                    "start": END.isoformat(),
                },
                "ads_edit": {
                    "kind": "ads",
                    "lever": "budget",
                    "campaign_key": key,
                    "daily_budget": 300_000,
                },
                "affiliate": {"kind": "affiliate", "item_id": a, "commission_pct": 8},
            }
            saved_kinds: dict[str, str] = {}
            for name, version in versions.items():
                out = await builder.evaluate_versions(
                    session, report.shop_id, [S(**version)], as_of=END, now=NOW
                )
                v = out["versions"][0]
                assert v["ok"], (name, v.get("refusal"))
                assert v["result"] is not None and v["result"]["days"] >= 1, name
                if name == "affiliate":
                    # S2-F2: the sample shop knows today's commission (affiliate period rows)
                    text = json.dumps(v, ensure_ascii=False, default=str)
                    assert "Chưa biết hoa hồng hiện tại" not in text, text[:2000]
                # "Chọn" saves the card the reviewer then approves, like a real seller
                async with session.begin_nested() as nested:
                    saved = await builder.choose(
                        session, report.shop_id, [S(**version)], 0, primary=False,
                        acknowledge_breaches=True, actor=actor, as_of=END, now=NOW,
                    )  # fmt: skip
                    saved_kinds[name] = saved["card"]["change_kind"]
                    await nested.rollback()
            assert saved_kinds["ads_edit"] == "ads_budget"
            assert saved_kinds["ads_new"] == "ads_new_campaign"


async def test_every_advertised_product_shows_its_own_ads_figures(engine):
    """P100 S2-D3 (prod check 2026-11-13): with "Doanh số trực tiếp" in the ads report, each
    advertised product has a ROAS thực tế above 0 in Dịch vụ hiển thị, and an edit that really
    changes the budget gives a result with a Δ lợi nhuận (not "thiếu phí hoặc giá vốn")."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.sample_shop.catalog import PRODUCTS
    from juli_backend.services.shopee_builder import service as builder
    from tests.unit.test_shopee_builder import S

    factory, report = await _load(engine)
    advertised = {p.item_id for p in PRODUCTS if p.campaign is not None}
    assert advertised
    async with factory() as session:
        async with with_shop_scope(session, report.shop_id):
            camps = await builder.ads_campaigns(session, report.shop_id, as_of=END, now=NOW)
            seen = {
                p["item_id"]: p["roas_direct"] for c in camps["campaigns"] for p in c["products"]
            }
            assert advertised <= set(seen), seen
            assert all(seen[i] is not None and float(seen[i]) > 0 for i in advertised), seen
            camp = camps["campaigns"][0]
            current = camp.get("daily_budget") or 300_000
            out = await builder.evaluate_versions(
                session,
                report.shop_id,
                [
                    S(
                        kind="ads",
                        lever="budget",
                        campaign_key=camp["campaign_key"],
                        daily_budget=int(float(current)) + 150_000,
                    )
                ],
                as_of=END,
                now=NOW,
            )
            v = out["versions"][0]
            assert v["ok"], v.get("refusal")
            warnings = [w["type"] for w in v["result"].get("warnings", [])]
            assert "profit_unknown" not in warnings, v["result"]


def _own_delta(wire, result):
    """The result's own Δ gmv / orders / profit (its own days). The wire shows a metric that is
    within normal swing as null and lists it in ``within_noise``; any value it does show must be
    the same number."""
    out = {
        m: float(getattr(result.likely, m) - getattr(result.before, m))
        for m in ("gmv", "orders", "profit")
    }
    for m, v in out.items():
        shown = wire["delta"][m]
        shown = shown["value"] if isinstance(shown, dict) else shown
        if shown is None:
            assert m in wire["within_noise"]
        else:
            assert m not in wire["within_noise"] and shown == pytest.approx(v, rel=0.01, abs=0.06)
    return out


async def test_combo_and_set_estimates_on_the_sample_shop_follow_its_own_orders(engine):
    """2026-11-15 (prod S2): Combo "mua 2 giảm 5 % / mua 3 giảm 8 %" on Nước rửa chén + Túi rác gave
    ΔGMV +4,34 tr on +1,6 đơn (every one-unit order "reached" Mua 2: a 100 % take-up), and a set
    at 110k gave +1,07 tr whatever its price, with no cost for the buyers who switch to it."""
    from statistics import median

    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.sample_shop.catalog import PRODUCTS
    from juli_backend.services.shopee_builder import service as builder
    from juli_backend.services.shopee_builder.engine.engine import run as engine_run
    from juli_backend.services.shopee_builder.engine_families import (
        adapters,
        common,
        integrate,
        option_for,
    )
    from tests.unit.test_shopee_builder import S

    factory, report = await _load(engine)
    nrc, tdr = PRODUCTS[0].item_id, PRODUCTS[2].item_id
    combo = S(
        kind="combo",
        item_ids=[nrc, tdr],
        discount_type="pct",
        tiers=[{"qty": 2, "value": 5}, {"qty": 3, "value": 8}],
    )
    set2 = S(
        kind="variation_set",
        item_id=nrc,
        new_variations=[{"name": "Set 2 chai", "price": 110_000, "pack_count": 2}],
    )
    async with factory() as session:
        async with with_shop_scope(session, report.shop_id):
            ctx = await builder.build_context(session, report.shop_id, [combo], as_of=END, now=NOW)
            combo_done, _ = integrate.evaluate(ctx, combo)
            f = adapters.combo_facts(combo, ctx.env)
            # 65 % of the orders held 2+ units before the combo (day 10), 60 % while it ran
            assert f.reach is not None and f.reach.p50 == 0 and f.near_share > Decimal("0.38")
            out = await builder.evaluate_versions(
                session, report.shop_id, [combo, set2], as_of=END, now=NOW
            )
            c, s = (v["result"] for v in out["versions"])
            # combo: only the badge's CTOR prior moves orders; ΔGMV = those orders × AOV
            # the engine reports the middle-PROFIT draw's orders/GMV, so the sample's KOL lines
            # (S2-F2) and the shop's phí dịch vụ (437bea66, a cheaper net discount) move which
            # draw is the middle one (350_716 / 2.9 before; 669_480 / 5.5 with no service fee)
            # F5 (owner 2026-11-16): a metric within normal swing is null ("—") on the wire, so
            # the figures are read from the OptionResult, and a shown wire value must equal them
            cd = _own_delta(c, combo_done.result)
            # F2 base (14-day window) + F7 floor on the AOV lever (1,1 % basket lift on the
            # 23,9 tr base) moved the middle-profit draw again: 475_055 / 1,65 (was 450_153 / 3,7)
            # Batch 1123-a (phí dịch vụ learned per shop): the generator's Phí Dịch Vụ is 7,9 % of
            # the paid value; the learned service part is that minus the 3.000đ hạ tầng the formula
            # already charges = 5,86 % (was 7,9 %, which charged hạ tầng twice). A cheaper fee
            # changes each draw's profit, so a different draw is the middle one, exactly as in
            # the 437bea66 note above (350_716 vs 669_480 for a service fee on / off): 341_945 and
            # 2,79 orders here. Only the choice of draw moved, not the combo's reach or take-up.
            # Batch 1123-e5: hạ tầng is its own line inside Phí Dịch Vụ (learned rate 7,71 %), and
            # batch 1124-a (decision #39): each product's ad cost is the campaign's Connector day
            # spend x its share in the ads report by product. Both shift the draws' profits, so a
            # different draw is the middle one. The combo's reach and take-up are unchanged.
            # Track P (#42-#44): every draw's extra orders are now valued at Lợi nhuận đóng góp (one
            # rate, before ads and affiliate) instead of the after-ads profit per order, so a
            # different draw is the middle-PROFIT one: 389_340 on 3,17 orders (was 336_249 /
            # 2,74). The combo's reach and take-up are unchanged.
            # F1 (2026-11-25): the base is the real 30 days (208 đơn, 25,1 tr: the picker's figure).
            # The middle-PROFIT draw is ONE of 4000 whose profits are nearly equal (Δ profit is the
            # tier's cost, -918k ± 0,3 % over any seed), so its ΔGMV is arbitrary: 254k .. 970k over
            # 60 seeds. A 1 % change of one source moves it 679k -> 292k. Pinned here: what is
            # stable (Δ profit, the median over seeds) and that before / after / Δ reconcile.
            # 5a below: the middle is now a mean, so its ΔGMV is pinned as well.
            # #117(b): Túi đựng rác's giá vốn is 40 % of its price (was 47 %), so the combo's extra
            # orders on it earn more: -907k (was -918_479). The tier's cost is unchanged.
            assert c["detail"]["before"]["orders"] == sum(
                ctx.env.view.window_totals.split(i).orders for i in (nrc, tdr)
            )
            before, after = c["detail"]["before"], c["detail"]["likely"]
            assert after["gmv"] == pytest.approx(after["orders"] * after["aov"], rel=1e-9)
            assert before["gmv"] == pytest.approx(before["orders"] * before["aov"], rel=1e-9)
            assert cd["gmv"] == pytest.approx(after["gmv"] - before["gmv"], rel=1e-9)
            # tag 2 merge (4c #102 + 5a): the combo's tier discount is in the price, so its cost
            # moved -918_479 -> -903_626; the 5a figures below were re-derived on the merged code.
            # Tag 1 #119 (combo lines are Connector lines, re-priced before the combo): -882_341;
            # #117(b) (Túi đựng rác at 40 % giá vốn, was 47 %): -869_868
            # Batch 1203b (phí cố định learned per item from settled orders): the bag's learned
            # rate is its own settled rate on the buyer-paid base (the sample generator charges
            # 10,5 %, same as the default), so the pin stays
            # G3 (owner 2026-12-20): a variation whose pack the name cannot tell keeps an assumed
            # cost until the seller sets its pack (D488); nothing is hard-coded: -859_203. Pinned
            # within 0,1 %: the old value (-866_699) is inside 1 %, which would not catch a revert
            # t3-sample-seed (D488): the sample now seeds pack_count 1 for the single-bottle
            # variations next to "Combo 3 chai", so their cost is the real 27k, not an assumed
            # share of the price: the tier's cost -859_203 -> -866_699 (0,87 %).
            assert cd["profit"] == pytest.approx(-866_699, rel=0.001)
            option = common.floor_prior_drivers(
                option_for(combo, ctx, integrate.extras_for(combo_done.base))
            )
            seeds = [engine_run(combo_done.base, option, seed=k) for k in range(15)]
            gmvs = [float(r.likely.gmv - r.before.gmv) for r in seeds if r.likely is not None]
            # 5a (owner #99): the middle column is the MEAN of the scenarios ranked 45-55 % by Δ
            # profit, so the shown ΔGMV is stable: 433_551 on 2,65 orders at seed 0, 410k .. 452k
            # over 15 seeds (was one draw: 254k .. 970k); the seed median 422_914 (was 351_471).
            # With 4c (#102) merged: 419_334 -> 433_551, median 417_370 -> 422_914; with tag 1 #119:
            # 411_447 on 2,67 orders, 391k .. 435k over 15 seeds, median 405_236; with #117(b):
            # 417_359, 395k .. 435k, median 407_120
            assert cd["gmv"] == pytest.approx(417_359, rel=0.02)
            assert median(gmvs) == pytest.approx(407_120, rel=0.05)
            assert max(gmvs) - min(gmvs) <= 0.15 * median(gmvs)
            # never a GMV with almost no orders (445.900đ on 0,31 đơn): reach is 0 at P50, so over
            # the seeds the typical gain is its extra orders at today's AOV
            aovs = [float(r.likely.gmv / r.likely.orders) for r in seeds if r.likely is not None]
            assert median(aovs) == pytest.approx(before["aov"], rel=0.01)
            ctx = await builder.build_context(session, report.shop_id, [set2], as_of=END, now=NOW)
            base = integrate.base_for(ctx.env, [nrc], "")
            o = option_for(set2, ctx, integrate.extras_for(base))
            # the AOV prior (5,2 %) × the set's 6,8 % off ÷ the 10 % reference
            assert o.drivers[0].lift is not None
            assert o.drivers[0].lift.p50 == pytest.approx(Decimal("0.03536"))
            # 48 of the 109 orders already buy 2+ single bottles: they switch to the set
            assert o.offers and o.offers[0].use_share.p50 == Decimal(48) / Decimal(109)
            set_done, _ = integrate.evaluate(ctx, set2)
            sd = _own_delta(s, set_done.result)
            # F2: the base is the adaptive window's level (was 791_214 on the fixed 30 days)
            # Track P (#42-#44): the middle-profit draw on the contribution basis (one rate for
            # the extra orders and the AOV effect): 806_567 (was 856_463 on the after-ads basis)
            # F1: on the real 30 days (109 đơn, 14,8 tr): 779_549
            # tag 1 #119 (the base AOV is the combo price on the combo lines): 755_932
            assert sd["gmv"] == pytest.approx(755_932, rel=0.02)
            assert s["cost"]["total"] > 0 and sd["profit"] < 0


async def test_the_affiliate_programme_has_three_kols_and_a_known_commission(engine):
    """P100 S2-F2 (Tự tạo check 2026-11-15): Affiliate gave no estimate ("Chưa biết hoa hồng hiện
    tại") and the KOL tool had no KOL. The affiliate-stream orders now carry their KOL and a 10 %
    commission, and the period totals per product and per KOL are posted."""
    from juli_backend.models.shopee_profit import ShopeeAffiliateLine
    from juli_backend.services.sample_shop.catalog import AFFILIATE_RATE, KOLS
    from juli_backend.services.shopee_analytics import loaders
    from juli_backend.services.shopee_analytics.windows import Window

    shop = generate(END)
    datasets = {p.dataset for p in shop.posts}
    assert {"affiliate_order_lines", "affiliate_product_period", "affiliate_partner_period"} <= (
        datasets
    )
    factory, report = await _load(engine)
    async with factory() as session:
        handles = (
            await session.execute(
                select(ShopeeAffiliateLine.kol_handle, func.count()).group_by(
                    ShopeeAffiliateLine.kol_handle
                )
            )
        ).all()
        assert {h for h, _ in handles} == {h for _, h in KOLS}
        window = Window(END - timedelta(days=29), END)
        aff = await loaders.load_affiliate(session, report.shop_id, window)
    assert len(aff.partners) == len(KOLS)
    assert aff.product_commission and all(v > 0 for v in aff.product_commission.values())
    lines = [p for p in shop.posts if p.dataset == "affiliate_order_lines"]
    rows = [r for p in lines for r in p.body["rows"]]
    # the commission is on what the buyer paid (after the shop's combo / voucher)
    assert rows and all(0 < r["cost"] <= round(r["order_value"] * AFFILIATE_RATE) for r in rows)


def _income_rows() -> list[dict]:
    posts = [p for p in generate(END).posts if p.dataset == "order_income"]
    return [r for p in posts for r in p.body["rows"]]


def test_income_rows_carry_phi_ha_tang_as_their_own_line_inside_phi_dich_vu():
    """Batch 1123-e5 (owner #25/#33/#34): like a real Shopee income file, every order has
    phí hạ tầng (3.000đ) as its own field, and Phí Dịch Vụ states it inside (7,9 % + 3.000đ)."""
    from juli_backend.services.shopee_profit.fees import INFRASTRUCTURE_FEE

    rows = _income_rows()
    assert rows
    for r in rows:
        assert r["fee_infra"] == int(INFRASTRUCTURE_FEE)
        assert r["fee_service"] >= r["fee_infra"]
        # the payout's gross (payout + every fee + net shipping) is what the buyer paid: never
        # more than the price plus the shipping the buyer paid, so hạ tầng is deducted once
        gross = r["payout"] + r["fee_fixed"] + r["fee_service"] + r["fee_payment"]
        assert gross + r["net_shipping_cost"] <= r["product_price"] + r["ship_buyer_paid"]


def test_the_fee_learner_reads_7_9_percent_on_the_sample_income():
    """Batch 1123-e5: Phí Dịch Vụ minus the own hạ tầng line is the generator's 7,9 % basis
    (it was 5,86 % when the sample had no hạ tầng part inside Phí Dịch Vụ)."""
    from juli_backend.services.shopee_analytics.fee_table import learn_service_rate

    rows = [
        (Decimal(r["product_price"]), Decimal(r["fee_service"]), Decimal(r["fee_infra"]), None)
        for r in _income_rows()
    ]
    rate = learn_service_rate(rows)
    # 7,71 % not 7,90 %: the 7,9 % is taken on the buyer-paid value (after vouchers) while the
    # learner divides by the product price (before them), so vouchers pull it down by 0,19 pt
    assert rate is not None and abs(rate - Decimal("0.079")) <= Decimal("0.0025")


async def test_offers_are_the_vouchers_plus_the_combo_discounts_counted_once(engine, sample):
    """#119 + #117(b), owner #122 (the loader is run by hand after tag 2 deploys): the generator's
    combo lines are Connector lines (deal price after the combo, the combo also on
    ``bundle_discount``), and the tag 2 profit engine reads them so that Ưu đãi on Tổng quan is
    the shop vouchers plus the combo discounts, the combo counted ONCE (not again as a price cut).
    Pinned for the 30 days ending END: 218.000 vouchers + 1.330.100 combo = 1.548.100."""
    from scripts.sample_shop.catalog import PRODUCTS

    rows = [r for p in sample.posts if p.dataset == "order_lines" for r in p.body["rows"]]
    vouchers = sum(r["shop_voucher_share"] or 0 for r in rows)
    combo = sum(r["bundle_discount"] or 0 for r in rows)
    price_cut = sum((r["original_price"] - r["deal_price"]) * r["qty"] for r in rows)
    assert (vouchers, combo) == (218_000, 1_330_100)
    assert price_cut == combo  # the deal price already holds the combo: one discount, not two
    factory, report = await _load(engine)
    async with factory() as session:
        body = await queries.overview(session, report.shop_id, period="30d")
    assert body["five_numbers"]["discount"]["vnd_after"] == vouchers + combo == 1_548_100
    # #117(b): Túi đựng rác's giá vốn is 40 % of each variation's price (was 47 %)
    (tdr,) = [p for p in PRODUCTS if p.parent_sku == "HN-TDR"]
    assert [(v.price, v.cost) for v in tdr.variations] == [(49_000, 19_500), (59_000, 23_500)]


def test_the_ads_days_carry_direct_orders_like_connector_0_3_37(sample):
    """Owner rule (the sample mirrors a real shop): every Connector ads day states Shopee's
    "Đơn hàng trực tiếp" / "Doanh số trực tiếp" (``direct_order`` / ``direct_gmv``), within the
    broad figures, so the Chat ads frame has the campaign's own orders."""
    rows = _rows(sample, "ads_campaign_daily")
    assert rows
    for r in rows:
        assert isinstance(r.get("direct_order"), int) and isinstance(r.get("direct_gmv"), int)
        assert 0 <= r["direct_order"] <= r["broad_order"]
        assert 0 <= r["direct_gmv"] <= r["broad_gmv"]
    assert sum(r["direct_order"] for r in rows) > 0


async def test_chats_ads_figures_are_the_ads_cards_own_orders(engine):
    """T1 D1 one-number rule: Chat's own orders per campaign (and so CPA and ads profit) are the
    figure Đo lường measures an applied ads card on (``measure.load_campaign_days``), for the
    same campaign and window; on the sample shop they are known (not "—")."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.analytics_agent import step4
    from juli_backend.services.analytics_agent.data_service import ServiceData
    from juli_backend.services.shopee_recommendations.measure import load_campaign_days

    factory, report = await _load(engine)
    a, b = END - timedelta(days=6), END

    class W:
        cur = (a, b)

        def label(self) -> str:
            return "7 ngày qua"

    async with factory() as session:
        async with with_shop_scope(session, report.shop_id):
            measured = await load_campaign_days(session, report.shop_id, a, b)

    def scoped():
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def cm():
            async with factory() as s, with_shop_scope(s, report.shop_id):
                yield s

        return cm()

    rows = await ServiceData(scoped, report.shop_id).campaign_rows(a, b)
    figs = step4.ads_figures(rows, W())
    assert figs["campaigns"]
    for c in figs["campaigns"]:
        want = sum(d.orders for d in measured[c["key"]].values())
        assert c["own_orders"] == pytest.approx(want) and want > 0
        assert c["cpa"] == pytest.approx(c["spend"] / c["own_orders"])
        assert c["ads_profit"] == pytest.approx(
            c["own_orders"] * (c["profit_per_order"] - c["cpa"])
        )


async def test_one_number_chat_card_and_do_luong_own_orders(engine):
    """T1 one-number rule: for one campaign and the card's own window, the ads card's "now" own
    orders (``ads_history`` × the cancel keep), Chat's ads figures and Đo lường's basis
    (``measure.load_campaign_days``) are the same figure, and so are CPA and ads profit."""
    from contextlib import asynccontextmanager

    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.analytics_agent import step4
    from juli_backend.services.analytics_agent.data_service import ServiceData
    from juli_backend.services.shopee_builder.engine_families import integrate
    from juli_backend.services.shopee_recommendations.loader import load_env
    from juli_backend.services.shopee_recommendations.measure import load_campaign_days

    factory, report = await _load(engine)
    async with factory() as session:
        async with with_shop_scope(session, report.shop_id):
            env = await load_env(session, report.shop_id, as_of=END, now=NOW)
            assert env is not None
            a, b = env.view.window.start, env.view.window.end
            measured = await load_campaign_days(session, report.shop_id, a, b)
    keep = 1 - float(env.cancel_rate or 0)
    hist = {h.key: h for h in integrate.ads_history(env)}

    @asynccontextmanager
    async def scoped():
        async with factory() as s, with_shop_scope(s, report.shop_id):
            yield s

    class W:
        cur = (a, b)

        def label(self) -> str:
            return "30 ngày qua"

    figs = step4.ads_figures(await ServiceData(scoped, report.shop_id).campaign_rows(a, b), W())
    assert figs["campaigns"]
    for c in figs["campaigns"]:
        card = float(hist[c["key"]].direct_orders) * keep
        do_luong = sum(d.orders for d in measured[c["key"]].values())
        assert card == pytest.approx(do_luong) and do_luong > 0
        assert c["own_orders"] == pytest.approx(do_luong)
        ppo = float(integrate.campaign_profit_per_order(env, c["key"], hist[c["key"]]))
        assert c["profit_per_order"] == pytest.approx(ppo)
        assert c["ads_profit"] == pytest.approx(card * (ppo - c["spend"] / card))


async def test_a_shopee_grant_counts_as_a_credential(session):
    """GAP-c1-sample-loader-shopee-grants: a shop with only a ``shopee_credentials`` grant is a
    connected shop, so the loader's refusal sees it; a shop with none is not refused."""
    from juli_backend.repositories.shopee_credentials import ShopeeCredentialRepo
    from juli_backend.services.sample_shop.loader import _has_credentials
    from tests.support.builders import make_tenant

    _, bare = await make_tenant(session)
    _, connected = await make_tenant(session)
    await ShopeeCredentialRepo(session).save_grant(
        connected.id,
        app="erp",
        environment="sandbox",
        shopee_shop_id=2000002,
        access_token="ACC",
        refresh_token="REF",
        access_expires_at=datetime(2030, 1, 1),
    )
    await session.flush()
    assert await _has_credentials(session, connected.id) is True
    assert await _has_credentials(session, bare.id) is False
