"""Batch 7 C5 (owner D369): the six tax.* fee-VAT keys count in their fee; the first nonzero value
of any is flagged; vat_amount / pit_amount are stored and never counted. Synthetic payloads."""

from __future__ import annotations

from decimal import Decimal

import pytest

from juli_backend.services.ingest import tiktok_mapper as tm
from tests.unit.test_b6_x6_tiktok_fee_keys import _settle

D = Decimal


@pytest.fixture(autouse=True)
def _fresh_flags():
    tm._FLAGGED_FEE_VAT.clear()
    yield
    tm._FLAGGED_FEE_VAT.clear()


def test_the_six_fee_vat_keys_are_counted_in_their_fee_and_negated_like_fee_keys():
    tax = {k: "-1000" for k in tm.FEE_VAT_TAX_KEYS}
    out = _settle({"platform_commission_amount": "-5000"}, tax)
    s = out.settlement
    assert len(tm.FEE_VAT_TAX_KEYS) == 6
    assert s.fee_fixed == D(5000) + D(1000)  # the referral fee VAT joins the commission column
    assert s.fee_other == D(1000) * 5
    assert set(out.fee_other_breakdown) == {
        f"tax.{k}" for k, c in tm.FEE_VAT_TAX_KEYS.items() if c == tm.OTHER_COLUMN
    }


def test_vat_and_pit_stay_stored_and_never_a_fee():
    out = _settle({}, {"vat_amount": "-300", "pit_amount": "-70"})
    s = out.settlement
    assert (s.vat_withheld, s.pit_withheld) == (D(300), D(70))
    assert s.fee_other == 0 and not s.fee_fixed


def test_the_first_nonzero_value_is_flagged_once_and_zero_is_not():
    zero = _settle({"platform_commission_amount": "-5000"}, {"smart_promotion_fee_tax_amount": "0"})
    assert not any(w.startswith(tm.WARN_FEE_VAT_TAX) for w in zero.warnings)
    first = _settle({}, {"smart_promotion_fee_tax_amount": "-40"})
    assert f"{tm.WARN_FEE_VAT_TAX}:smart_promotion_fee_tax_amount" in first.warnings
    again = _settle({}, {"smart_promotion_fee_tax_amount": "-40"})
    assert not any(w.startswith(tm.WARN_FEE_VAT_TAX) for w in again.warnings)
