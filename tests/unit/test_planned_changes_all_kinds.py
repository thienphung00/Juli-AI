"""D372: the planned-changes import accepts every card kind a builder user can create. One valid
row per family through preview + apply on a synthetic shop, one refusal per new problem code,
and the refusals (Shop+, product_gms, video, keywords, listing combo, KOL). Invented data only."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from sqlalchemy import select

from juli_backend.models.planned_changes import PlannedChangeRef
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.services import planned_changes as pc
from juli_backend.services.planned_changes import kind_rows as kr
from juli_backend.services.planned_changes import rows as pr
from juli_backend.services.shop_inputs import xlsx_io
from juli_backend.services.shopee_builder import specs as sp
from juli_backend.services.shopee_recommendations import manual
from tests.support.shopee_reco import seed_reco_shop

TODAY = date(2026, 10, 20)
NOW = datetime(2026, 10, 20, 3, 0)
KEYS = [k for k, _, _ in pr.COLUMNS] + [k for k, _, _ in kr.INPUT_COLUMNS]
HEADER = [label for _, label, _ in pr.COLUMNS] + [h for _, h, _ in kr.INPUT_COLUMNS]
CAMPAIGN = "Chiến dịch nhóm"


def _row(**cells):
    return [cells.get(k, "") for k in KEYS]


def _xlsx(*rows) -> bytes:
    return xlsx_io.write_workbook(
        [xlsx_io.SheetSpec(pr.SHEET, [HEADER, *rows], widths=[10] * len(HEADER))]
    )


def _ctx(**over) -> pr.Context:
    base = {
        "today": TODAY,
        "known_items": {"1001": "Sản phẩm một", "1002": "Sản phẩm hai", "1003": "Sản phẩm ba"},
        "campaigns": [
            pr.CampaignRef("cg1", CAMPAIGN, "9001"),
            pr.CampaignRef("sp1", "DVHT Shop+ chính", "9002", "shop_plus"),
            pr.CampaignRef("gms1", "product_gms", "9003", "auto"),
        ],
    }
    base.update(over)
    return pr.Context(**base)


def _checked(*rows, ctx=None):
    parsed, missing = pr.parse_sheet([HEADER, *rows], TODAY)
    assert not missing
    return pr.check_rows(parsed, ctx or _ctx())


def _kinds(checked, row=2):
    return [p.kind for p in checked.rejected.get(row, [])]


# one valid row per family
VALID = {
    "ads_budget": dict(kind="Đổi ngân sách ngày", campaign=CAMPAIGN, budget="150.000"),
    "ads_roas_target": dict(kind="Đổi ROAS mục tiêu", campaign=CAMPAIGN, roas="4"),
    "ads_new_campaign": dict(
        kind="Chiến dịch quảng cáo mới", items="1001, 1002", budget="200.000", start="25/10/2026"
    ),
    "ads_add_product": dict(
        kind="Thêm sản phẩm vào chiến dịch nhóm", item_id="1003", campaign=CAMPAIGN
    ),
    "product_discount": dict(kind="Chương Trình Của Shop", items="1001, 1002", value="20"),
    "price": dict(kind="Giá", item_id="1001", change_pct="-5"),
    "min_spend_voucher": dict(
        kind="Mã Giảm Giá · đơn tối thiểu", discount_type="%", value="5", min_spend="200.000"
    ),
    "flash_sale": dict(kind="Flash Sale Của Shop", item_id="1001", price="79.000", units="50"),
    "bundle_deal": dict(
        kind="Combo Khuyến Mãi", items="1001, 1002", discount_type="%", tiers="2:5; 3:10"
    ),
    "add_on": dict(kind="Mua Kèm Deal Sốc", item_id="1001", addons="1002 = 50.000"),
    "gift": dict(kind="Mua Để Nhận Quà", gift="1002", trigger="mua 1001"),
    "affiliate_commission": dict(
        kind="Đổi hoa hồng chiến dịch mở rộng", items="1001, 1002", commission="8"
    ),
    "variation_set": dict(kind="Phân loại hàng", item_id="1001", after="Set 3 | 270.000 | S3 | 10"),
}


# ------------------------------------------------------------------------------- F1a / F1b


def test_every_manual_kind_has_an_alias_and_every_label_resolves():
    for key in manual.MANUAL_KINDS:
        if key == "combo_multi":
            assert pr.parse_kind(key) == "bundle_deal"
            continue
        assert pr.parse_kind(key) == key
        from juli_backend.services.shopee_recommendations.kinds import KINDS

        assert pr.parse_kind(KINDS[key].label) == key
    assert pr.parse_kind("Chiến dịch quảng cáo mới") == "ads_new_campaign"
    assert pr.parse_kind("ngan sach") == "ads_budget"


def test_unknown_kind_lists_the_accepted_names_and_mega_sale_is_unknown():
    c = _checked(_row(ref="X1", item_id="1001", kind="Mega Sale"))
    (problem,) = c.rejected[2]
    assert problem.kind == "unknown_kind"
    assert "Chiến dịch quảng cáo mới" in problem.detail and "Combo Khuyến Mãi" in problem.detail


def test_input_headers_match_folded_and_the_old_12_columns_are_unchanged():
    assert [k for k, _, _ in pr.COLUMNS][:3] == ["ref", "item_id", "kind"] and len(pr.COLUMNS) == 12
    header = ["Mã", "Loai", "CHIEN DICH", "ngan sach ngay", "Ngay thuc hien"]
    rows, missing = pr.parse_sheet([header, ["a1", "ngân sách", CAMPAIGN, "50000", ""]], TODAY)
    assert not missing and rows[0].spec["daily_budget"] == 50000
    assert rows[0].spec["campaign_key"] == CAMPAIGN  # resolved at check time


# ------------------------------------------------------------------------------- F1c


def test_item_id_is_needed_only_for_item_kinds():
    ok = _checked(_row(ref="A1", **VALID["ads_budget"]))
    assert not ok.rejected and ok.rows[0].spec["campaign_key"] == "cg1"
    c = _checked(_row(ref="A2", **{**VALID["flash_sale"], "item_id": ""}))
    assert _kinds(c) == ["missing_input"]


def test_missing_input_bad_input_unknown_campaign_and_unknown_item():
    c = _checked(_row(ref="A1", kind="Đổi ngân sách ngày", campaign=CAMPAIGN))
    assert _kinds(c) == ["missing_input"]
    c = _checked(_row(ref="A1", **{**VALID["ads_budget"], "budget": "abc"}))
    assert _kinds(c) == ["bad_input"]
    c = _checked(_row(ref="A1", **{**VALID["ads_budget"], "campaign": "Không có"}))
    assert _kinds(c) == ["unknown_campaign"]
    c = _checked(_row(ref="A1", **{**VALID["bundle_deal"], "items": "1001, 404"}))
    assert _kinds(c) == ["unknown_item"]
    c = _checked(_row(ref="A1", **{**VALID["ads_budget"], "budget": "5.000"}))
    assert not c.rejected  # the builder, not the sheet, refuses a low budget (preview)


# ------------------------------------------------------------------------------- refusals


def test_shop_plus_product_gms_keywords_video_listing_combo_and_kol_are_refused():
    c = _checked(_row(ref="A1", **{**VALID["ads_budget"], "campaign": "DVHT Shop+ chính"}))
    assert _kinds(c) == ["not_writable"] and "Shop+" in c.rejected[2][0].detail
    c = _checked(_row(ref="A1", **{**VALID["ads_budget"], "campaign": "product_gms"}))
    assert _kinds(c) == ["not_writable"] and "GMV Max" in c.rejected[2][0].detail
    c = _checked(_row(ref="A1", kind="Từ khoá và giá thầu quảng cáo", campaign=CAMPAIGN))
    assert _kinds(c) == ["not_writable"] and "từ khoá/giá thầu" in c.rejected[2][0].detail
    c = _checked(_row(ref="A1", kind="ads_keywords", campaign="DVHT Shop+ chính"))
    assert "Shop+" in c.rejected[2][0].detail
    c = _checked(_row(ref="A1", item_id="1001", kind="Listing combo mới"))
    assert _kinds(c) == ["not_writable"]
    for kind in ("Gửi mẫu cho KOL", "Mời KOL"):
        c = _checked(_row(ref="A1", item_id="1001", kind=kind))
        assert _kinds(c) == ["not_writable"] and "KOL" in c.rejected[2][0].detail
    labels = pr.REJECTION_LABELS
    assert all(
        k in labels
        for k in (
            "missing_input",
            "bad_input",
            "unknown_campaign",
            "not_writable",
            "builder_refused",
        )
    )


def test_a_title_keeps_the_six_kind_rules_and_the_limit():
    from juli_backend.services.shopee_recommendations import config

    c = _checked(
        _row(
            ref="T1",
            item_id="1001",
            kind="Sửa tên sản phẩm",
            after="x" * (config.MAX_TITLE_CHARS + 1),
        )
    )
    assert _kinds(c) == ["title_too_long"]


# ------------------------------------------------------------------------------- F1d template


def test_the_template_has_every_column_one_example_per_family_and_a_guide():
    sheets = xlsx_io.read_workbook(pc.build_template())
    assert list(sheets)[0] == pr.SHEET and "Hướng dẫn" in sheets
    head = sheets[pr.SHEET][0]
    assert head == HEADER
    examples, missing = pr.parse_sheet(sheets[pr.SHEET], TODAY)
    assert not missing and len(examples) >= 8
    guide = "\n".join(" ".join(str(c) for c in r if c) for r in sheets["Hướng dẫn"])
    for label in pr.ALL_KIND_LABELS.values():
        assert label in guide


# ------------------------------------------------------------------------------- F1e / F1f


@pytest.fixture
async def shop(session):
    seeded = await seed_reco_shop(session)
    await session.commit()
    return seeded


@pytest.fixture
def typed_campaigns(monkeypatch):
    """The synthetic shop has no Connector campaign snapshot: give every campaign a type string
    through the one hook (D376), as 7-B's stored type will."""
    from juli_backend.services.planned_changes import importer

    monkeypatch.setattr(importer, "stored_campaign_type", lambda info, key: "product_search")


async def test_an_untyped_campaign_is_refused_in_the_preview(session, shop):
    data = _xlsx(_row(ref="U1", **VALID["ads_budget"]))
    preview = await pc.preview_import(session, shop.shop_id, data, now=NOW)
    (plan,) = preview.plans
    assert [p.kind for p in plan.problems] == ["not_writable"] and plan.action == "rejected"
    assert "chỉ nhập được DVHT Sản phẩm" in plan.problems[0].detail


@pytest.mark.parametrize("name", sorted(VALID))
async def test_one_valid_row_per_family_previews_and_applies(session, shop, typed_campaigns, name):
    data = _xlsx(_row(ref="R1", reason="Kế hoạch", window="7", **VALID[name]))
    preview = await pc.preview_import(session, shop.shop_id, data, now=NOW)
    (plan,) = preview.plans
    assert [p.kind for p in plan.problems] == [] and plan.action == "create", plan.problems
    assert plan.card["scope"] and plan.card["change_kind"] in manual.MANUAL_KINDS
    result = await pc.apply_import(
        session,
        shop.shop_id,
        data,
        actor=pc.Actor("seller", user_id=shop.user.id),
        reason="Kế hoạch tháng 10",
        now=NOW,
    )
    await session.commit()
    assert result.created == 1
    ref = await session.scalar(select(PlannedChangeRef))
    proposal = await session.get(ShopProposal, ref.card_id)
    assert proposal.code.startswith("JC-")
    payload = await pc.importer.store.card_payload(session, shop.shop_id, ref.card_id)
    assert payload["origin"] == "import" and payload["external_ref"] == "R1"
    assert payload["versions"] and payload["versions"][0]["change_kind"] in manual.MANUAL_KINDS


async def test_the_builder_refusal_is_a_row_problem_with_its_own_text(
    session, shop, typed_campaigns
):
    data = _xlsx(
        _row(ref="B1", **{**VALID["ads_budget"], "budget": "5.000"}),
        _row(ref="V1", kind="Mã Giảm Giá", discount_type="%", value="5", scope="video"),
    )
    preview = await pc.preview_import(session, shop.shop_id, data, now=NOW)
    by_ref = {p.row.ref: p for p in preview.plans}
    for ref in ("B1", "V1"):
        (problem,) = by_ref[ref].problems
        assert (
            problem.kind == "builder_refused"
            and problem.detail
            and by_ref[ref].action == "rejected"
        )
    assert "100.000" in by_ref["B1"].problems[0].detail


def test_cells_over_the_builders_own_limits_are_bad_input():
    many = ", ".join(str(1000 + i) for i in range(sp.MAX_COMBO_PRODUCTS + 1))
    c = _checked(_row(ref="A1", **{**VALID["product_discount"], "items": many}))
    assert "bad_input" in _kinds(c)
    tiers = "; ".join(f"{i}:{i}" for i in range(2, sp.MAX_COMBO_TIERS + 3))
    c = _checked(_row(ref="A1", **{**VALID["bundle_deal"], "tiers": tiers}))
    assert _kinds(c) == ["bad_input"]
    addons = "; ".join(f"{1001 + i} = 5.000" for i in range(sp.MAX_ADDONS + 1))
    c = _checked(_row(ref="A1", **{**VALID["add_on"], "addons": addons}))
    assert "bad_input" in _kinds(c)


def test_a_campaign_without_a_type_string_is_refused_and_the_name_never_accepts():
    """D376: no type string -> refused with a reason; a Shop+ name still refuses."""

    assert pc.importer._type_class(None, "k9", "Chiến dịch tháng 12") == "unknown"
    assert pc.importer._type_class({"campaign_type": ""}, "k9", "Tên trung tính") == "unknown"
    assert pc.importer._type_class({"campaign_type": "product_search"}, "k9", "x") == "product"
    assert pc.importer._type_class({"campaign_type": "shop"}, "k9", "x") == "shop_plus"
    assert pc.importer._type_class(None, "k9", "DVHT Shop+ 1") == "shop_plus"
    ctx = _ctx(campaigns=[pr.CampaignRef("k9", "Tên trung tính", "9", "unknown")])
    c = _checked(_row(ref="A1", **{**VALID["ads_budget"], "campaign": "Tên trung tính"}), ctx=ctx)
    assert _kinds(c) == ["not_writable"]
    assert "chỉ nhập được DVHT Sản phẩm" in c.rejected[2][0].detail
    ok = _ctx(campaigns=[pr.CampaignRef("k9", "Tên trung tính", "9", "product")])
    c = _checked(_row(ref="A1", **{**VALID["ads_budget"], "campaign": "Tên trung tính"}), ctx=ok)
    assert not c.rejected


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("product_manual", "product"),
        ("product_mpd", "product"),
        ("product_gms", "auto"),
        ("shop_manual", "shop_plus"),
        ("live_stream", "unknown"),
    ],
)
def test_the_connector_stored_ad_type_classes_an_untyped_campaign(
    stored: str, expected: str
) -> None:
    """B7 merge wiring (D376 c): a campaign with no snapshot type takes the ad type the Connector
    stored on its daily ads rows; Livestream and the automatic campaign never pass as DVHT SP."""
    assert pc.importer._type_class({"stored_ad_type": stored}, "camp-a", "Chiến dịch A") == expected


def test_the_snapshot_type_wins_over_the_stored_ad_type() -> None:
    info = {"campaign_type": "shop_homepage", "stored_ad_type": "product_manual"}
    assert pc.importer._type_class(info, "camp-a", "Chiến dịch A") == "shop_plus"


def test_the_overview_names_the_columns_each_kind_needs_and_may_fill():
    from juli_backend.api.routes import planned_changes_common as common

    data = common.overview()["data"]
    by_key = {k["key"]: k for k in data["all_kinds"]}
    assert set(by_key) == set(pr.ALL_KIND_LABELS)
    assert by_key["ads_budget"]["required"] == ["ref", "kind", "campaign", "budget"]
    assert by_key["ads_budget"]["optional"] == ["start", "end"]
    assert by_key["ads_budget"]["label"] == pr.ALL_KIND_LABELS["ads_budget"]
    new = by_key["ads_new_campaign"]
    assert new["required"] == ["ref", "kind", "items", "budget", "start"]
    assert new["optional"] == ["item_id", "roas", "end", "name", "scope"]
    listing = next(k for k in pr.KIND_LABELS)
    assert by_key[listing]["required"] == ["ref", "kind", "item_id", "after"]
    assert by_key[listing]["optional"] == []
    base = ["ref", "kind", "item_id"]
    for k in ("title", "description_first_line", "cover_image", "variation_restructure"):
        assert (by_key[k]["required"], by_key[k]["optional"]) == ([*base, "after"], [])
    assert (by_key["listing_hide"]["required"], by_key["listing_hide"]["optional"]) == (base, [])
    assert (by_key["listing_relist"]["required"], by_key["listing_relist"]["optional"]) == (
        base,
        ["after"],
    )
    known = {k for k, _, _ in pr.COLUMNS} | {k for k, _, _ in kr.INPUT_COLUMNS}
    for info in by_key.values():  # every key is a real sheet column, and none is listed twice
        keys = info["required"] + info["optional"]
        assert set(keys) <= known and len(keys) == len(set(keys))
    assert data["input_columns"]  # the global list stays


def test_column_keys_agree_with_the_guide_headers():
    heads = {k: h for k, h, _ in pr.COLUMNS} | kr.INPUT_HEADERS
    joined = "Mã sản phẩm hoặc Danh sách sản phẩm"
    for key, d in kr.DEFS.items():
        required, optional = kr.column_keys_of(key)
        guide_req, guide_opt = kr.columns_of(key)
        if d.items == "many":  # the guide joins the two product columns into one cell
            assert "items" in required and "item_id" in optional
            assert [heads[k] for k in required if k != "items"] == [
                h for h in guide_req if h != joined
            ]
            assert joined in guide_req
        else:
            assert [heads[k] for k in required] == guide_req
        assert [heads[k] for k in optional if k != "item_id" or d.items != "many"] == guide_opt


@pytest.mark.parametrize("kind", list(pr.KIND_LABELS))
def test_a_listing_kinds_after_column_matches_what_the_importer_does_with_it(kind):
    required, optional = kr.column_keys_of(kind)
    assert ("after" in required) + ("after" in optional) <= 1
    row = pr.PlannedRow(
        row=2,
        ref="X",
        item_id="1",
        kind=kind,
        kind_text=kind,
        before_text="",
        after_text="",
        reason="",
        cost=None,
        on=None,
        window_days=None,
        depends_on=(),
        decision=None,
        status="pending",
    )
    pr._parse_after(row)
    refused_when_empty = any(p[0] in ("empty_after", "bad_variations") for p in row.problems)
    assert refused_when_empty == ("after" in required)
    if "after" in optional:  # relist reads a stock when one is given
        row.after_text = "12"
        pr._parse_after(row)
        assert row.inputs == {"stock": 12}
    if "after" not in required and "after" not in optional:  # hide: a value is ignored
        row.after_text = "anything"
        pr._parse_after(row)
        assert row.inputs == {}


# ------------------------------------------------------------------- Seller Centre header names

_OLD_HEADERS = {
    "Mục tiêu ROAS": "ROAS mục tiêu",
    "Giá trị đơn hàng tối thiểu (đ)": "Đơn tối thiểu (đ)",
}


def test_template_headers_follow_the_seller_centre_names():
    head = [h for _, h, _ in kr.INPUT_COLUMNS]
    for new, old in _OLD_HEADERS.items():
        assert new in head
        assert old not in head
    sheets = xlsx_io.read_workbook(pc.build_template())
    first = sheets[pr.SHEET][0]
    for new, old in _OLD_HEADERS.items():
        assert new in first
        assert old not in first


def test_a_file_with_the_old_headers_still_imports():
    old_header = [_OLD_HEADERS.get(h, h) for h in HEADER]
    assert old_header != HEADER
    rows = [
        _row(ref="R1", kind="Đổi ROAS mục tiêu", campaign=CAMPAIGN, roas="4"),
        _row(
            ref="V1",
            kind="Mã Giảm Giá · đơn tối thiểu",
            discount_type="%",
            value="5",
            min_spend="200.000",
        ),
    ]
    old, old_missing = pr.parse_sheet([old_header, *rows], TODAY)
    new, new_missing = pr.parse_sheet([HEADER, *rows], TODAY)
    assert not old_missing and not new_missing
    assert [(r.spec, r.inputs, r.problems) for r in old] == [
        (r.spec, r.inputs, r.problems) for r in new
    ]
    assert old[0].spec is not None and old[1].spec is not None
    assert not pr.check_rows(old, _ctx()).rejected
