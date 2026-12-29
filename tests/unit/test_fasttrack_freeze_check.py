"""``fasttrack/bin/freeze_check.py``: what counts as a window not equal to its days.

GAP-freeze-check-false-zero: on a real 7-day window six profit components came back missing
while their days summed to values, each line printed ``API-NONE``, and the summary still said
``differences=0`` because only ``DIFF`` was counted. Invented figures.
"""

from __future__ import annotations

import asyncio
import importlib.util
import re
import sys
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]


def _mod():
    spec = importlib.util.spec_from_file_location(
        "freeze_check_under_test", REPO / "fasttrack/bin/freeze_check.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["freeze_check_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


def _statuses(api, days):
    fc = _mod()
    return {k: st for k, _, _, st in fc.compare(api, days) if k in {*api, *days}}


def test_a_missing_window_value_against_a_day_sum_is_a_difference():
    fc = _mod()
    api = {"gmv": 1000, "profit": None, "gross_profit": None, "margin_pct": None}
    days = {
        "gmv": D(1000),
        "profit": D(78564),
        "gross_profit": D(90000),
        "margin_pct": D("12.5"),
    }
    rows = fc.compare(api, days)
    by_key = {k: st for k, _, _, st in rows}
    assert by_key["gmv"] == "OK"
    assert [by_key[k] for k in ("profit", "gross_profit", "margin_pct")] == ["API-NONE"] * 3
    assert sum(fc.is_difference(st) for _, _, _, st in rows) == 3


def test_statuses_by_case():
    assert _statuses({"gmv": 100}, {"gmv": D("100.5")}) == {"gmv": "OK"}
    assert _statuses({"gmv": 100}, {"gmv": D(102)}) == {"gmv": "DIFF"}
    assert _statuses({"margin_pct": 10}, {"margin_pct": D("10.05")}) == {"margin_pct": "OK"}
    assert _statuses({"margin_pct": 10}, {"margin_pct": D("10.2")}) == {"margin_pct": "DIFF"}
    assert _statuses({"cost_ads": None}, {"cost_ads": None}) == {"cost_ads": "OK"}
    # the window prints 0 for a cost with no day value: equal, not a difference
    assert _statuses({"cost_ads": 0}, {"cost_ads": None}) == {"cost_ads": "OK"}
    assert _statuses({"cost_ads": 500}, {"cost_ads": None}) == {"cost_ads": "DAYS-NONE"}
    assert _statuses({"cost_ads": None}, {"cost_ads": D(0)}) == {"cost_ads": "API-NONE"}


def test_which_statuses_count():
    fc = _mod()
    counted = {st: fc.is_difference(st) for st in ("OK", "DIFF", "API-NONE", "DAYS-NONE")}
    assert counted == {"OK": False, "DIFF": True, "API-NONE": True, "DAYS-NONE": True}


def test_the_summary_line_counts_through_is_difference():
    """The run loop must not go back to counting ``DIFF`` alone."""
    source = (REPO / "fasttrack/bin/freeze_check.py").read_text("utf-8")
    assert source.count("bad += is_difference(st)") == 1
    assert 'st == "DIFF"' not in source


GATE = {"profit": None, "gmv_share_pct": 15.6, "ads_charged": 0, "orders": 4}


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        (GATE, True),  # share under 70
        ({**GATE, "gmv_share_pct": 110.0, "ads_charged": 5000}, True),  # share over 100
        ({**GATE, "gmv_share_pct": 0.0}, True),  # shop GMV shown, nothing covered
        ({**GATE, "gmv_share_pct": 70.0}, False),  # in bounds, lower edge
        ({**GATE, "gmv_share_pct": 100.0}, False),  # in bounds, upper edge
        ({**GATE, "gmv_share_pct": None}, False),  # no share: the missing value counts
        ({**GATE, "profit": 1000}, False),  # profit present
        ({**GATE, "ads_charged": None}, False),  # withheld for missing ads data
        ({**GATE, "ads_charged": None, "gmv_share_pct": 110.0}, False),
        ({**GATE, "orders": 0, "gmv_share_pct": 0.0}, False),  # no known-cost order: native None
        ({"profit": None}, False),  # block without ads or share
        ({}, False),
        (None, False),
    ],
)
def test_the_cost_gate_is_read_from_the_windows_own_profit_block(block, expected):
    assert _mod().cost_gated(block) is expected


class _Savepoint:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def begin_nested(self):
        return _Savepoint()


def test_a_gate_read_that_works_excuses_and_says_so():
    fc = _mod()

    async def overview():
        return {"shop_profit": GATE}

    got = asyncio.run(fc.read_cost_gate(_Session(), overview))
    assert got == (True, ", profit withheld by the cost-coverage gate")
    ok = {"shop_profit": {**GATE, "profit": 5}}

    async def overview_ok():
        return ok

    assert asyncio.run(fc.read_cost_gate(_Session(), overview_ok)) == (False, "")


def test_a_gate_read_that_raises_excuses_nothing_and_is_noted():
    fc = _mod()

    async def overview():
        raise RuntimeError("boom")

    got = asyncio.run(fc.read_cost_gate(_Session(), overview))
    assert got == (False, ", cost gate not read (RuntimeError)")


def test_a_failing_savepoint_also_excuses_nothing():
    fc = _mod()

    class Broken:
        def begin_nested(self):
            raise ValueError("no savepoint")

    async def overview():
        return {"shop_profit": GATE}

    got = asyncio.run(fc.read_cost_gate(Broken(), overview))
    assert got == (False, ", cost gate not read (ValueError)")


def test_a_gated_window_excuses_net_profit_and_its_margin_only():
    fc = _mod()
    api = dict.fromkeys(
        ("profit", "margin_pct", "gross_profit", "contribution", "margin_gross_pct")
    )
    days = {k: D(10) for k in api}
    by_key = {k: st for k, _, _, st in fc.compare(api, days, gated=True) if k in api}
    assert by_key == {
        "profit": "GATED",
        "margin_pct": "GATED",
        "gross_profit": "API-NONE",
        "contribution": "API-NONE",
        "margin_gross_pct": "API-NONE",
    }
    assert fc.is_difference("GATED") is False
    ungated = {k: st for k, _, _, st in fc.compare(api, days) if k in api}
    assert set(ungated.values()) == {"API-NONE"}


# ---- GAP-freeze-check-views-product-r1: overview views/clicks and product-scope GMV families


def test_overview_views_and_clicks_are_compared_with_the_stored_shop_day_sums():
    fc = _mod()
    days = {"views": D(8000), "clicks": D(400)}
    rows = fc.compare_overview({"views": 4600, "clicks": 400}, days)
    assert [(k, st) for k, _, _, st in rows] == [
        ("overview_views", "DIFF"),
        ("overview_clicks", "OK"),
    ]
    assert [st for *_, st in fc.compare_overview({}, days)] == ["API-NONE"] * 2
    assert [st for *_, st in fc.compare_overview({"views": 5, "clicks": 5}, {})] == [
        "DAYS-NONE"
    ] * 2
    assert all(fc.is_difference(st) for *_, st in fc.compare_overview({}, days))


def test_day_sums_add_views_and_clicks_of_the_days_with_order_data():
    fc = _mod()

    class Row:
        orders = 1
        net_revenue_known = None

        def __init__(self):
            self.detail: dict = {}

        def __getattr__(self, name):
            return None

    a, b = Row(), Row()
    a.views, a.product_clicks, b.views, b.product_clicks = 10, 1, None, 2
    skipped = Row()
    skipped.orders, skipped.views, skipped.product_clicks = None, 999, 999
    got = fc.day_sums([a, b, skipped])
    assert (got["views"], got["clicks"]) == (D(10), D(3))


def test_top_products_rank_by_stored_gmv_and_skip_non_products():
    fc = _mod()
    rows = [("a", D(5)), ("b", D(9)), ("a", D(5)), ("__r__", D(99)), ("sku:x", D(99)), ("c", None)]
    assert fc.top_products(rows, 5, "__r__") == [("a", D(10)), ("b", D(9))]
    assert fc.top_products(rows, 1, "__r__") == [("a", D(10))]
    assert fc.top_products(rows, 0, "__r__") == []
    assert fc.top_products([("z", D(1)), ("y", D(1))], 2, "") == [("y", D(1)), ("z", D(1))]


class _Day:
    def __init__(self, day, orders=1):
        self.day, self.orders = day, orders


def _families(fc, *, platform="tiktok", products=5, overview=None, product_gmv=None, rows=None):
    async def read_overview():
        if overview is None:
            raise RuntimeError("boom")
        return {"shop_metrics": overview}

    async def read_rows():
        if rows is None:
            raise ValueError("no rows")
        return rows

    async def read_gmv(item):
        return product_gmv(item)

    return asyncio.run(
        fc.read_families(
            _Session(),
            platform,
            shop_rows=[_Day("d1"), _Day("d2"), _Day("d3", orders=None)],
            read_product_rows=read_rows,
            days={"views": D(100), "clicks": D(10)},
            read_overview=read_overview,
            read_product_gmv=read_gmv,
            products=products,
        )
    )


def test_the_families_count_differences_and_never_print_a_product_id():
    fc = _mod()
    rows = [("secret-1", "d1", D(700)), ("secret-1", "d2", D(300)), ("secret-2", "d1", D(50))]
    rows.append(("secret-3", "d3", D(9999)))  # a day without order data is not summed
    fam = _families(
        fc,
        overview={"views": 60, "clicks": 10},
        product_gmv=lambda item: {"secret-1": 1000, "secret-2": 40}[item],
        rows=rows,
    )
    text = "\n".join(fam.lines)
    assert "secret" not in text
    assert [ln.split()[:3] for ln in fam.lines] == [
        ["overview_views", "api=", "60"],
        ["overview_clicks", "api=", "10"],
        ["product", "1", "gmv"],
        ["product", "2", "gmv"],
        ["products", "compared:", "2"],
    ]
    assert fam.lines[-1].strip() == "products compared: 2 of 2 (limit 5)"
    assert fam.lines[0].endswith("DIFF") and fam.lines[1].endswith("OK")
    assert fam.lines[2].endswith("OK") and fam.lines[3].endswith("DIFF")
    assert fam.counts == {"overview": 1, "product_gmv": 1}
    assert fam.unread == {"overview": 0, "product_gmv": 0}
    assert fam.note == ""


def test_products_zero_turns_the_product_family_off_and_n_limits_it():
    fc = _mod()
    rows = [(f"i{n}", "d1", D(n)) for n in range(1, 4)]
    off = _families(fc, products=0, overview={"views": 100, "clicks": 10}, rows=rows)
    assert not any("product" in ln for ln in off.lines) and off.note == ""
    assert off.unread == {"overview": 0, "product_gmv": 0}
    two = _families(fc, products=2, overview={}, rows=rows, product_gmv=lambda i: int(i[1:]))
    assert len([ln for ln in two.lines if ln.startswith("  product ")]) == 2
    assert two.lines[-1].strip() == "products compared: 2 of 2 (limit 2)"


def test_a_family_that_cannot_be_read_counts_nothing_and_is_named():
    fc = _mod()
    fam = _families(fc, overview=None, rows=None)
    assert fam.counts == {"overview": 0, "product_gmv": 0}
    assert fam.unread == {"overview": 1, "product_gmv": 1}
    assert fam.note == (
        ", overview views/clicks not read (RuntimeError), product GMV not read (ValueError)"
    )
    assert fam.lines == []


def test_a_platform_without_the_reads_prints_one_n_a_line():
    fc = _mod()
    fam = _families(fc, platform="lazada", overview={"views": 1})
    assert len(fam.lines) == 1 and "n/a" in fam.lines[0]
    assert fam.counts == {"overview": 0, "product_gmv": 0} and fam.unread["overview"] == 0


def test_one_overview_read_is_shared_and_its_failure_is_kept():
    fc = _mod()
    calls = []

    async def good():
        calls.append(1)
        return {"x": 1}

    async def bad():
        calls.append(1)
        raise KeyError("k")

    async def twice(once):
        return [await once(), await once()]

    assert asyncio.run(twice(fc.OverviewOnce(good))) == [{"x": 1}] * 2 and calls == [1]
    calls.clear()
    once = fc.OverviewOnce(bad)
    for _ in range(2):
        with pytest.raises(KeyError):
            asyncio.run(once())
    assert calls == [1]


def test_the_run_loop_prints_the_families_line_before_the_unchanged_summary_line():
    source = (REPO / "fasttrack/bin/freeze_check.py").read_text("utf-8")
    assert source.index("FREEZE_FAMILIES shop_kpis=") < source.index("FREEZE_CHECK shops=")
    # the earlier fields keep their names and order; `not_read=` is appended at the end
    assert (
        source.count('f"FREEZE_CHECK shops={len(shops)} windows={len(windows)} differences={bad} "')
        == 1
    )


def test_no_stored_product_days_counts_as_not_read_not_as_a_pass():
    fc = _mod()
    fam = _families(fc, overview={"views": 100, "clicks": 10}, rows=[], product_gmv=lambda i: 0)
    assert fam.unread == {"overview": 0, "product_gmv": 1}
    assert fam.counts == {"overview": 0, "product_gmv": 0}
    assert "no stored product days" in fam.note
    assert any("(not read)" in ln for ln in fam.lines)


def test_one_failing_product_is_reported_alone_and_the_others_are_compared():
    fc = _mod()

    def gmv(item):
        if item == "bad":
            raise KeyError("x")
        return 100

    rows = [("bad", "d1", D(300)), ("ok", "d1", D(100)), ("low", "d2", D(50))]
    fam = _families(fc, overview={}, rows=rows, product_gmv=gmv)
    shown = [ln for ln in fam.lines if ln.startswith("  product ")]
    assert shown[0].strip() == "product 1 gmv: not read (KeyError)"
    assert shown[1].startswith("  product 2 gmv ") and shown[2].startswith("  product 3 gmv ")
    assert fam.lines[-1].strip() == "products compared: 2 of 3 (limit 5)"
    assert fam.unread["product_gmv"] == 1 and fam.counts["product_gmv"] == 1  # product 3: 100 vs 50
    assert fam.note == ", product GMV not read for 1 product(s)"


class _Recording(_Session):
    """A session that records the savepoints and fails a read run outside of one."""

    def __init__(self):
        self.open = 0
        self.entered = 0

    def begin_nested(self):
        outer = self

        class Sp(_Savepoint):
            async def __aenter__(self):
                outer.open += 1
                outer.entered += 1
                return self

            async def __aexit__(self, *exc):
                outer.open -= 1
                return False

        return Sp()


def test_every_read_of_the_families_runs_inside_a_savepoint():
    fc = _mod()
    sess = _Recording()
    inside = []

    async def overview():
        inside.append(sess.open)
        raise RuntimeError("boom")

    async def rows():
        inside.append(sess.open)
        return [("i1", "d1", D(5)), ("i2", "d1", D(2))]

    async def gmv(item):
        inside.append(sess.open)
        return 5

    fam = asyncio.run(
        fc.read_families(
            sess,
            "tiktok",
            shop_rows=[_Day("d1")],
            read_product_rows=rows,
            days={},
            read_overview=overview,
            read_product_gmv=gmv,
        )
    )
    assert inside == [1, 1, 1, 1] and sess.entered == 4  # overview, rows, one per product
    assert fam.unread == {"overview": 1, "product_gmv": 0}  # a failed overview is only that
    assert fam.counts["product_gmv"] == 1  # the later reads still ran (product 2: 5 vs 2)


def test_exit_codes_one_for_differences_two_for_an_incomplete_read():
    fc = _mod()
    assert [fc.exit_code(d, n) for d, n in ((0, 0), (3, 0), (0, 2), (3, 2))] == [0, 1, 2, 1]


def test_main_returns_the_exit_code_rule_and_the_summary_ends_with_not_read(
    monkeypatch, tmp_path, capsys
):
    fc = _mod()
    shop_file = tmp_path / "shop.id"
    shop_file.write_text("00000000-0000-0000-0000-000000000001")
    seen = {}
    for result, rc in (("0 0", 0), ("0 3", 2), ("4 3", 1)):
        bad, unread = (int(x) for x in result.split())

        async def fake_run(shops, windows, products, _b=bad, _u=unread):
            seen["products"] = products
            return "body", _b, _u

        monkeypatch.setattr(fc, "run", fake_run)
        got = fc.main(["--shop-file", str(shop_file), "--window", "7d", "--products", "3"])
        assert got == rc and seen["products"] == 3
    capsys.readouterr()


def _drive(monkeypatch, fc, engine, *, boom=False):
    """``fc.run`` itself over the SQLite fixture engine: only the production read engine and the
    READ ONLY statements (Postgres syntax) are stood in for."""
    from types import SimpleNamespace

    from juli_backend.services.shopee_analytics import queries

    async def no_dispose():
        return None

    async def read_only(session, md):
        return None

    monkeypatch.setattr(engine.sync_engine, "dispose", lambda *a, **k: None, raising=False)
    fakes = {
        "smoke_deploy": SimpleNamespace(ro_engine=lambda: engine),
        "metric_diff": SimpleNamespace(RO_SESSION_SETTINGS=()),
    }
    monkeypatch.setattr(fc, "_load", lambda name: fakes[name])
    monkeypatch.setattr(fc, "open_read_only", read_only)
    monkeypatch.setattr(type(engine), "dispose", lambda self, *a, **k: no_dispose(), raising=False)
    if boom:

        async def raising(*a, **k):
            raise RuntimeError("boom")

        monkeypatch.setattr(queries, "overview", raising)


def _figures(ln):
    """``(window value, day sum, status)`` of one printed row."""
    m = re.search(r"api=\s*(\S+)\s+sum_days=\s*(\S+).*\s(\S+)$", ln)
    assert m, ln
    return m.groups()


def _line(out, prefix):
    return next(ln for ln in out.splitlines() if ln.startswith(prefix))


def _fields(line):
    return dict(p.split("=") for p in line.split()[1:])


@pytest.mark.usefixtures("ungated_profit")
class TestRunItself:
    """``run()`` over the TikTok synthetic seed: window bounds, counts and not-read marking."""

    async def test_run_reports_the_known_gaps_with_exact_figures_and_counts_them(
        self, session, engine, monkeypatch
    ):
        from tests.unit.test_r3_freeze_window_equals_days_more import TT_SPAN, _tiktok

        fc = _mod()
        shop = await _tiktok(session)
        await session.commit()
        _drive(monkeypatch, fc, engine)
        out, bad, not_read = await fc.run([shop.id], [TT_SPAN], 5)
        rows = {ln[:26].strip(): ln for ln in out.splitlines() if ln.startswith("  ")}
        for key, api, days in (
            ("overview_views", "4600", "8000"),
            ("overview_clicks", "230", "400"),
            ("product 1 gmv", "570000", "1200000.00"),
            ("product 2 gmv", "270000", "900000.00"),
        ):
            assert _figures(rows[key]) == (api, days, "DIFF"), rows[key]
        assert "products compared: 2 of 2 (limit 5)" in out
        fam = {k: int(v) for k, v in _fields(_line(out, "FREEZE_FAMILIES")).items()}
        assert (fam["overview"], fam["product_gmv"]) == (2, 2)
        last = out.splitlines()[-1]
        assert last.startswith("FREEZE_CHECK shops=1 windows=1 differences=")
        assert int(_fields(last)["differences"]) == bad == fam["shop_kpis"] + 4
        assert not_read == 0 and last.endswith("not_read=0")
        assert str(shop.id) not in out and "p1" not in out

    async def test_run_marks_an_unreadable_overview_as_not_read_and_still_reads_the_rest(
        self, session, engine, monkeypatch
    ):
        from tests.unit.test_r3_freeze_window_equals_days_more import TT_SPAN, _tiktok

        fc = _mod()
        shop = await _tiktok(session)
        await session.commit()
        _drive(monkeypatch, fc, engine, boom=True)
        out, bad, not_read = await fc.run([shop.id], [TT_SPAN], 5)
        fam = _fields(_line(out, "FREEZE_FAMILIES"))
        assert fam["overview_windows_not_read"] == "1" and fam["cost_gate_windows_not_read"] == "1"
        assert fam["product_gmv"] == "2" and fam["overview"] == "0"  # the product read went on
        assert not_read == 2 and out.splitlines()[-1].endswith("not_read=2")
        assert "overview views/clicks not read (RuntimeError)" in out
        assert fc.exit_code(bad, not_read) == 1  # differences win; the marker is in the line

    async def test_run_with_products_off_reads_no_product_and_a_narrow_window_changes_sums(
        self, session, engine, monkeypatch
    ):
        from datetime import timedelta

        from tests.unit.test_r3_freeze_window_equals_days_more import TT_SPAN, _tiktok

        fc = _mod()
        shop = await _tiktok(session)
        await session.commit()
        _drive(monkeypatch, fc, engine)
        out, _, _ = await fc.run([shop.id], [TT_SPAN], 0)
        assert "product 1" not in out and "products compared" not in out
        # a window one day shorter at either end must not see the same stored sums
        narrow, _, _ = await fc.run([shop.id], [(TT_SPAN[0] + timedelta(1), TT_SPAN[1])], 5)
        narrow2, _, _ = await fc.run([shop.id], [(TT_SPAN[0], TT_SPAN[1] - timedelta(1))], 5)
        wide, _, _ = await fc.run([shop.id], [TT_SPAN], 5)
        for other in (narrow, narrow2):
            assert _figures(_line(other, "  product 1 gmv")) != _figures(
                _line(wide, "  product 1 gmv")
            )


@pytest.mark.usefixtures("ungated_profit")
class TestOnTheSyntheticSeeds:
    """The tool must be red exactly where the strict xfails of
    ``test_r3_freeze_window_equals_days_more`` are red (the two critical open gaps)."""

    @staticmethod
    async def _read(session, shop, platform, span):
        from sqlalchemy import select

        from juli_backend.models.shopee_metrics import ShopeeProductMetricsDaily as P
        from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily as S
        from juli_backend.services.shopee_analytics import channel_split, queries
        from juli_backend.services.shopee_analytics.stored import ORDER_TYPE

        fc = _mod()
        sid, (start, end) = shop.id, span
        rows = list(
            (
                await session.execute(
                    select(S).where(
                        S.shop_id == sid,
                        S.order_type == ORDER_TYPE,
                        S.day >= start,
                        S.day <= end,
                    )
                )
            )
            .scalars()
            .all()
        )

        async def product_rows():
            got = await session.execute(
                select(P.item_id, P.day, P.gmv).where(
                    P.shop_id == sid,
                    P.order_type == ORDER_TYPE,
                    P.day >= start,
                    P.day <= end,
                )
            )
            return [tuple(r) for r in got.all()]

        async def product_gmv(item):
            got = await channel_split.channel_split(
                session, sid, period="custom", start=start, end=end, product_id=item,
                platform=platform,
            )  # fmt: skip
            return got["kpis"].get("gmv")

        async def overview():
            return await queries.overview(
                session, sid, period="custom", start=start, end=end, platform=platform
            )

        return await fc.read_families(
            session,
            platform,
            shop_rows=rows,
            read_product_rows=product_rows,
            days=fc.day_sums(rows),
            read_overview=overview,
            read_product_gmv=product_gmv,
        )

    async def test_the_tiktok_seed_reports_both_known_gaps_as_differences(self, session):
        from tests.unit.test_r3_freeze_window_equals_days_more import TT_SPAN, _tiktok

        shop = await _tiktok(session)
        fam = await self._read(session, shop, "tiktok", TT_SPAN)
        by_label = {ln[:26].strip(): _figures(ln) for ln in fam.lines if "api=" in ln}
        assert by_label == {
            "overview_views": ("4600", "8000", "DIFF"),
            "overview_clicks": ("230", "400", "DIFF"),
            "product 1 gmv": ("570000", "1200000.00", "DIFF"),
            "product 2 gmv": ("270000", "900000.00", "DIFF"),
        }
        assert fam.counts == {"overview": 2, "product_gmv": 2}
        assert fam.unread == {"overview": 0, "product_gmv": 0}
        assert "p1" not in "\n".join(fam.lines) and "p2" not in "\n".join(fam.lines)

    async def test_the_shopee_seed_is_green_where_its_reads_equal_their_days(self, session):
        from tests.support.shopee_analytics import CUR_END, CUR_START, seed_shopee_shop

        seeded = await seed_shopee_shop(session, rules=True)
        fam = await self._read(
            session, SimpleNamespace(id=seeded.shop_id), "shopee", (CUR_START, CUR_END)
        )
        assert fam.counts == {"overview": 0, "product_gmv": 0}, fam.lines
        assert len(fam.lines) >= 3  # views, clicks and at least one product were compared
