"""Batch 6 t6-x6 (B6-12, owner Q104 / D361): every settled TikTok fee item counts ONCE in profit.

One key table (``tiktok_mapper.FEE_KEYS``): each ``fee_tax_breakdown.fee`` key lands in one ladder
component or is never counted with its reason; an unknown key is a fee (``fee_other``) and is
logged once; ``tax.*`` is never a cost. ``fee_other`` is a fee in the settled profit and in the
learned rates for unsettled orders. Synthetic payloads and ids only (no shop, order or amount from
a real shop).
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, update

from juli_backend.models.order_costs import ORDER_LEVEL, OrderFinanceTransaction
from juli_backend.models.shopee_profit import ShopeeOrderIncome
from juli_backend.services.ingest import order_ref as refs
from juli_backend.services.ingest import tiktok_canonical as tc
from juli_backend.services.ingest import tiktok_mapper as tm
from juli_backend.services.ingest.canonical import profit_order_lines
from juli_backend.services.shopee_analytics import loaders, materialize
from juli_backend.services.shopee_profit import settled_fee_rates as sfr
from juli_backend.services.shopee_profit.income import (
    FEE_CODES,
    FEE_OTHER,
    IncomeOrder,
    split_income,
)
from juli_backend.services.shopee_profit.order_profit import SkuCost, line_profit
from tests.support.builders import make_shop, make_tenant, make_user

D = Decimal
SHOP = uuid.UUID("00000000-0000-4000-8000-0000000000b6")
CREATED = 1_790_000_000  # 2026-09-21 VN

#: every ``fee.*`` key the read-only probe of the settled TikTok orders saw (vendor field names)
PROBED_FEE_KEYS = (
    "affiliate_ads_commission_amount affiliate_commission_amount "
    "affiliate_commission_amount_before_pit affiliate_commission_deposit "
    "affiliate_commission_release affiliate_partner_commission_amount "
    "ai_business_autopilot_marketing_cost auto_post_shoppable_video_commission_fee "
    "bonus_cashback_service_fee_amount brand_amplification_program_commission "
    "brand_amplification_program_fee_tax brand_campaign_fee brand_campaign_fee_tax "
    "buyer_fault_return_shipping_fee campaign_period_fee_cfp_amount "
    "campaign_period_fee_cfp_tax_amount campaign_period_fee_sp_amount "
    "campaign_period_fee_sp_tax_amount campaign_resource_fee category_led_campaign_fee_amount "
    "category_led_campaign_fee_tax_amount cofunded_creator_bonus_amount "
    "cofunded_promotion_service_fee_amount cps_shop_ads_commission_tax_amount "
    "credit_card_handling_fee_amount dt_handling_fee_amount dynamic_commission_amount "
    "epr_pob_service_fee_amount external_affiliate_marketing_fee_amount "
    "failed_delivery_shipping_fee fee_per_item_sold_amount flash_sales_service_fee_amount "
    "gmv_max_ad_fee_amount gmv_max_coupon_fee installation_service_fee "
    "insurance_claim_adjustment insurance_fee live_specials_fee_amount mall_service_fee_amount "
    "new_customer_growth_package_fee platform_commission_amount "
    "platform_semi_managed_commission_fee platform_semi_managed_commission_fee_tax "
    "platform_special_service_fee_amount pre_order_service_fee_amount referral_fee_amount "
    "refund_administration_fee_amount seller_funded_user_spoint_service_fee "
    "seller_growth_fee_amount seller_paylater_handling_fee_amount sfp_service_fee_amount "
    "shipping_fee_guarantee_service_fee shipping_insurance_fee_tax_amount "
    "smart_promotion_fee_amount smart_shipping_fee_amount store_gmv_growth_package_fee "
    "tap_shop_ads_commission target_product_gmv_growth_package_fee transaction_fee_amount "
    "tsp_commission_amount vn_fix_infrastructure_fee voucher_xtra_service_fee_amount"
).split()


def _statement(fees: dict[str, str], tax: dict[str, str] | None = None) -> dict[str, Any]:
    """One SKU transaction in the finance 202501 shape; TikTok reports deductions negative."""
    return {
        "currency": "VND",
        "order_create_time": CREATED,
        "settlement_amount": "1",
        "sku_transactions": [
            {
                "sku_id": "600000000000000001",
                "statement_id": "500000000000000001",
                "quantity": "1",
                "revenue_amount": "200000",
                "revenue_breakdown": {"subtotal_before_discount_amount": "200000"},
                "fee_tax_breakdown": {"fee": fees, "tax": tax or {}},
                "shipping_cost_amount": "0",
            }
        ],
    }


def _settle(fees: dict[str, str], tax: dict[str, str] | None = None) -> tm.MappedSettlement:
    return tm.map_statement(_statement(fees, tax), shop_id=SHOP, order_ref="ref-b6-12")


# ---------------------------------------------------------------- the one key table


def test_every_probed_fee_key_has_one_row_in_the_table():
    assert sorted(set(PROBED_FEE_KEYS) - set(tm.FEE_KEYS)) == []
    assert len(PROBED_FEE_KEYS) == len(tm.FEE_KEYS) == 62


def test_each_counted_column_belongs_to_exactly_one_ladder_component():
    by_column: dict[str, set[str]] = {}
    for spec in tm.FEE_KEYS.values():
        if spec.column is not None:
            by_column.setdefault(spec.column, set()).add(str(spec.component))
    assert by_column == {
        "fee_fixed": {"fees"},
        "fee_payment": {"fees"},
        "fee_service": {"fees"},
        "fee_other": {"fees"},
        "return_ship_refund": {"shipping_net"},
        "return_ship_failed": {"shipping_net"},
        "affiliate_commission": {"affiliate_commission"},
        "fee_nttd": {"ads_spend"},
    }


def test_the_never_counted_keys_are_the_duplicate_and_the_timing_pair():
    assert tm.IGNORED_FEES == frozenset(
        {
            "affiliate_commission_amount_before_pit",
            "affiliate_commission_deposit",
            "affiliate_commission_release",
        }
    )
    assert [tm.FEE_KEYS[k].component for k in sorted(tm.IGNORED_FEES)] == [None, None, None]


# ---------------------------------------------------------------- one rule per test


def test_the_pre_pit_copy_of_the_affiliate_commission_is_not_counted_twice():
    s = _settle(
        {
            "affiliate_commission_amount": "-14000",
            "affiliate_commission_amount_before_pit": "-14000",
        }
    ).settlement
    assert s is not None
    assert (s.affiliate_commission, s.fee_other) == (D("14000"), D("0"))


def test_the_deposit_and_release_pair_is_never_a_cost():
    s = _settle(
        {
            "platform_commission_amount": "-20000",
            "affiliate_commission_deposit": "-9000",
            "affiliate_commission_release": "9000",
        }
    ).settlement
    assert s is not None
    assert (s.fee_fixed, s.fee_other, s.affiliate_commission) == (D("20000"), D("0"), None)


def test_no_tax_key_is_ever_a_cost_even_an_unknown_one():
    fees = {"platform_commission_amount": "-20000"}
    taxed = _settle(fees, {"vat_amount": "-1800", "pit_amount": "-900", "new_levy": "-500"})
    plain = _settle(fees)
    assert taxed.settlement is not None and plain.settlement is not None
    assert (taxed.settlement.vat_withheld, taxed.settlement.pit_withheld) == (D("1800"), D("900"))
    assert taxed.warnings == ()
    income = loaders.income_order(taxed.settlement)
    assert income.fees_total == loaders.income_order(plain.settlement).fees_total == D("20000")
    share = split_income(income, [D("200000")])[0]
    assert share.tax_withheld == D("0")


def test_an_unknown_fee_key_is_a_fee_and_is_logged_once(monkeypatch, caplog):
    monkeypatch.setattr(tm, "_LOGGED_UNKNOWN", set())
    fees = {"platform_commission_amount": "-20000", "brand_new_fee_amount": "-700"}
    with caplog.at_level(logging.WARNING, logger=tm.__name__):
        first = _settle(fees)
        second = _settle(fees)
    assert first.settlement is not None
    assert first.settlement.fee_other == D("700")
    assert first.fee_other_breakdown == {"brand_new_fee_amount": D("700")}
    assert first.warnings == second.warnings == ("fee_key_unknown:brand_new_fee_amount",)
    logged = [r for r in caplog.records if r.getMessage() == "tiktok_fee_key_unknown"]
    assert [r.__dict__["fee_key"] for r in logged] == ["brand_new_fee_amount"]


def test_an_insurance_claim_credit_lowers_the_fees():
    s = _settle(
        {
            "shipping_fee_guarantee_service_fee": "-1500",
            "insurance_claim_adjustment": "400",
        }
    ).settlement
    assert s is not None
    assert s.fee_other == D("1100")


def test_affiliate_ads_commission_is_commission_and_return_shipping_is_shipping():
    s = _settle(
        {
            "affiliate_commission_amount": "-8000",
            "affiliate_ads_commission_amount": "-1500",
            "tap_shop_ads_commission": "-500",
            "failed_delivery_shipping_fee": "-3000",
            "buyer_fault_return_shipping_fee": "-2000",
            "gmv_max_ad_fee_amount": "-6000",
        }
    ).settlement
    assert s is not None
    assert s.affiliate_commission == D("10000")
    assert (s.return_ship_failed, s.return_ship_refund) == (D("3000"), D("2000"))
    assert (s.fee_nttd, s.fee_other) == (D("6000"), D("0"))
    income = loaders.income_order(s)
    # the GMV Max ad spend is ads (as Shopee's E80 top-up), never a fee
    assert income.fees_total == D("0")
    assert income.return_shipping == D("5000")


def test_fee_other_is_stated_zero_on_a_settled_order_so_no_stale_value_survives():
    s = _settle({"platform_commission_amount": "-20000"}).settlement
    assert s is not None
    assert s.fee_other == D("0")


def test_counted_keys_add_up_to_tiktoks_own_fee_total():
    fees = {
        "platform_commission_amount": "-18014",
        "transaction_fee_amount": "-7699",
        "voucher_xtra_service_fee_amount": "-7699",
        "vn_fix_infrastructure_fee": "-2565",
        "shipping_fee_guarantee_service_fee": "-1717",
        "affiliate_commission_amount": "-14406",
        "affiliate_commission_amount_before_pit": "-14406",
    }
    s = _settle(fees).settlement
    assert s is not None
    counted = sum(
        (
            v or D(0)
            for v in (
                s.fee_fixed,
                s.fee_payment,
                s.fee_service,
                s.fee_other,
                s.affiliate_commission,
            )
        ),
        D(0),
    )
    # TikTok's fee_and_tax_amount of this (synthetic) order: -52100
    assert counted == D("52100")


# ---------------------------------------------------------------- profit: fee_other is a fee


def test_fee_other_is_in_the_settled_fees_and_split_over_the_lines():
    income = IncomeOrder(order_ref="r", fee_fixed=D("10000"), fee_other=D("1717"))
    assert income.fee_codes == (*FEE_CODES, FEE_OTHER)
    assert income.fees_total == D("11717")
    shares = split_income(income, [D("100000"), D("50000")])
    assert [dict(s.fees)[FEE_OTHER] for s in shares] == [D("1144.67"), D("572.33")]


def test_a_shopee_settlement_without_fee_other_keeps_its_fee_codes():
    income = IncomeOrder(order_ref="r", fee_fixed=D("10000"))
    assert income.fee_codes == FEE_CODES
    assert income.fees_total == D("10000")
    assert [code for code, _ in split_income(income, [D("100000")])[0].fees] == list(FEE_CODES)


def test_the_compute_input_charges_fee_other_once():
    mapped = _settle({"platform_commission_amount": "-20000", "sfp_service_fee_amount": "-2500"})
    assert mapped.settlement is not None
    order = tm.map_order(
        {
            "id": "900000000000000001",
            "status": "COMPLETED",
            "create_time": CREATED,
            "paid_time": CREATED + 60,
            "payment": {"currency": "VND"},
            "line_items": [
                {
                    "id": "1",
                    "product_id": "700000000000000001",
                    "sku_id": "600000000000000001",
                    "seller_sku": "SYN-A",
                    "original_price": "200000",
                    "seller_discount": "0",
                    "platform_discount": "0",
                    "currency": "VND",
                }
            ],
        },
        shop_id=SHOP,
    )
    settlement = dataclasses.replace(mapped.settlement, order_ref=order.lines[0].order_ref)
    out = profit_order_lines(list(order.lines), settlement)
    result = line_profit(out[0], SkuCost(sku="SYN-A", cogs=D("50000"), packaging=D("0")))
    assert result.fees == (
        ("phi_co_dinh", D("20000.00")),
        ("phi_dich_vu", D("0.00")),
        ("phi_xu_ly_giao_dich", D("0.00")),
        ("phi_dich_vu_piship", D("0.00")),
        (FEE_OTHER, D("2500.00")),
    )
    assert result.fees_total == D("22500.00")


# ---------------------------------------------------------------- B6-12b: learned rates


def test_the_learned_rates_cover_fee_other():
    rows = [
        (
            date(2026, 10, 20) + timedelta(days=i),
            {sfr.FEE_FIXED: D("10000"), FEE_OTHER: D("1000")},
            D("100000"),
        )
        for i in range(6)
    ]
    got = sfr.learn(rows)
    assert sfr.LEARNED_CODES == (sfr.FEE_FIXED, sfr.FEE_SERVICE, sfr.FEE_PAYMENT, FEE_OTHER)
    assert got.rates == {sfr.FEE_FIXED: D("0.1000"), FEE_OTHER: D("0.0100")}
    assert got.stamp == f"{sfr.FEE_FIXED}=0.1000;{FEE_OTHER}=0.0100"


async def test_the_shops_learned_rates_read_fee_other_from_its_settlements(session):
    from tests.unit.test_b6_x1_tiktok_parity import FIRST, _line, _settlement

    shop = await make_shop(session, await make_user(session), platform="tiktok")
    for i in range(6):
        day = FIRST + timedelta(days=i)
        row = _settlement(shop.id, i + 1, day)
        row.fee_other = D("1000")
        session.add_all([_line(shop.id, i + 1, day), row])
    await session.flush()
    got = await sfr.load(session, shop.id, "tiktok")
    assert got.rates == {
        sfr.FEE_FIXED: D("0.1000"),
        sfr.FEE_PAYMENT: D("0.0500"),
        FEE_OTHER: D("0.0100"),
    }


async def test_the_estimate_and_the_settled_profit_agree_with_fee_other(session):
    from tests.unit.test_b6_x1_tiktok_parity import DAY, FIRST, _before_ads, _day, _line
    from tests.unit.test_b6_x1_tiktok_parity import _settlement as settlement

    def with_other(row):
        row.fee_other = D("1000")
        row.payout = row.payout - D("1000")
        return row

    shop = await make_shop(session, await make_user(session), platform="tiktok")
    for i in range(6):
        day = FIRST + timedelta(days=i)
        session.add_all([_line(shop.id, i + 1, day), with_other(settlement(shop.id, i + 1, day))])
    session.add(_line(shop.id, 900, DAY))
    await session.flush()
    await materialize.rebuild_days(session, shop.id, [DAY])
    estimated = _before_ads(await _day(session, shop.id, DAY))
    session.add(with_other(settlement(shop.id, 900, DAY)))
    await session.flush()
    await materialize.rebuild_days(session, shop.id, [DAY])
    settled = _before_ads(await _day(session, shop.id, DAY))
    assert estimated == D("50667.00")
    assert settled == D("50667.00")


# ---------------------------------------------------------------- re-map of stored settlements


@pytest.fixture
def _order_ref_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(refs.ENV_MASTER, "unit-test-order-ref-master-key-0001")


class _Days:
    async def __call__(self, session, shop_id, days) -> None:
        return None


async def test_the_reconcile_re_maps_a_settlement_of_the_older_fee_rule(session, _order_ref_key):
    _, shop = await make_tenant(session, platform="tiktok")
    created = datetime(2026, 9, 21, 14, 13, 20)
    fetched = datetime(2026, 9, 30, 1, 5)
    order_id = "900000000000000001"
    session.add_all(
        [
            OrderFinanceTransaction(
                shop_id=shop.id,
                tiktok_order_id=order_id,
                tiktok_sku_id=ORDER_LEVEL,
                statement_id=ORDER_LEVEL,
                currency="VND",
                settlement_amount=D("186500"),
                shipping_cost_amount=D("0"),
                order_create_time=created,
                fetched_at=fetched,
            ),
            OrderFinanceTransaction(
                shop_id=shop.id,
                tiktok_order_id=order_id,
                tiktok_sku_id="600000000000000001",
                statement_id="st-1",
                currency="VND",
                quantity=1,
                settlement_amount=D("186500"),
                subtotal_before_discount_amount=D("200000"),
                fee_breakdown={
                    "fee.platform_commission_amount": "-10000",
                    "fee.shipping_fee_guarantee_service_fee": "-1500",
                    "fee.affiliate_ads_commission_amount": "-2000",
                },
                order_create_time=created,
                fetched_at=fetched,
            ),
        ]
    )
    await session.flush()
    await tc.apply_settlements(session, shop.id, order_ids=[order_id], days_fn=_Days())
    ref = refs.tiktok_ref_fn(shop.id)(order_id)
    # the row as the older rule stored it: the affiliate-ads commission inside fee_other
    await session.execute(
        update(ShopeeOrderIncome)
        .where(ShopeeOrderIncome.order_ref == ref)
        .values(
            source_version="tiktok:finance/202501", fee_other=D("3500"), affiliate_commission=None
        )
    )

    result = await tc.reconcile_shop(
        session,
        shop.id,
        start=date(2026, 9, 21),
        end=date(2026, 9, 21),
        queue=tc.InMemoryRefetchQueue(),
        days_fn=_Days(),
    )

    row = (
        await session.execute(select(ShopeeOrderIncome).execution_options(populate_existing=True))
    ).scalar_one()
    assert (result.outdated_settlements, result.settlements_written) == (1, 1)
    assert row.source_version == tm.STATEMENT_SOURCE_VERSION
    assert (row.fee_other, row.affiliate_commission) == (D("1500"), D("2000"))
    again = await tc.reconcile_shop(
        session,
        shop.id,
        start=date(2026, 9, 21),
        end=date(2026, 9, 21),
        queue=tc.InMemoryRefetchQueue(),
        days_fn=_Days(),
    )
    assert (again.outdated_settlements, again.settlements_written) == (0, 0)
