"""SAPI-C1 S1: Shopee request signing (spec G-1218-shopee-api v3 §6.7, §9).

Shopee signs every v2 call with a lowercase hex HMAC-SHA256 under the app's partner key:

- public APIs (auth/token/get, auth/access_token/get): ``partner_id + path + timestamp``;
- shop APIs: ``partner_id + path + timestamp + access_token + shop_id``.

Doc: https://open.shopee.com/developer-guide/20 (Authorization and Authentication), the
"Signature" section. The vectors below were NOT copied from that page (its data feed refused
the fetch on 2026-12-19, see the t1 report); they were computed with an independent
implementation, ``openssl dgst -sha256 -hmac``, over the base strings shown, so the test pins
the construction against a second implementation rather than against itself. The construction
itself is the one the SAPI-V0 sandbox probes signed with successfully (token get, refresh and
shop calls, evidence/sandbox/summary-2026-12-18.md).
"""

from __future__ import annotations

import hashlib
import hmac
import re

from juli_backend.integrations.shopee.signing import (
    public_base_string,
    shop_base_string,
    sign,
    sign_public,
    sign_shop,
)

KEY = "test-partner-key-0000"
PARTNER_ID = 1000001
TIMESTAMP = 1700000000
SHOP_ID = 2000002
ACCESS_TOKEN = "TEST_ACCESS_TOKEN_A"

#: printf '%s' "1000001/api/v2/auth/token/get1700000000" | openssl dgst -sha256 -hmac KEY
PUBLIC_VECTOR = "2a219902d51d3ddc35a8b18c2e664e56afcd2ecaa8423958d0bd5192d7ca031a"
#: printf '%s' "1000001/api/v2/shop/get_shop_info1700000000TEST_ACCESS_TOKEN_A2000002" | openssl ...
SHOP_VECTOR = "50e90132dcf4fc63c786cc7b51ad276b7aa30dd249445e7cbabcc896cfc806db"


def test_public_base_string_is_partner_path_timestamp():
    assert (
        public_base_string(PARTNER_ID, "/api/v2/auth/token/get", TIMESTAMP)
        == "1000001/api/v2/auth/token/get1700000000"
    )


def test_shop_base_string_appends_access_token_and_shop_id():
    assert (
        shop_base_string(PARTNER_ID, "/api/v2/shop/get_shop_info", TIMESTAMP, ACCESS_TOKEN, SHOP_ID)
        == "1000001/api/v2/shop/get_shop_info1700000000TEST_ACCESS_TOKEN_A2000002"
    )


def test_public_signature_matches_the_fixed_vector():
    assert sign_public(PARTNER_ID, KEY, "/api/v2/auth/token/get", TIMESTAMP) == PUBLIC_VECTOR


def test_shop_signature_matches_the_fixed_vector():
    signature = sign_shop(
        PARTNER_ID, KEY, "/api/v2/shop/get_shop_info", TIMESTAMP, ACCESS_TOKEN, SHOP_ID
    )
    assert signature == SHOP_VECTOR


def test_signature_is_lowercase_hex_sha256():
    signature = sign(KEY, "anything")
    assert re.findall(r"[0-9a-f]{64}", signature) == [signature]
    expected = hmac.new(KEY.encode(), b"anything", hashlib.sha256).hexdigest()
    assert signature == expected


def test_an_empty_partner_key_is_refused():
    import pytest

    with pytest.raises(ValueError) as excinfo:
        sign("", "base")
    assert str(excinfo.value) == "Refusing to sign with an empty partner key"
