"""Shopee Open Platform v2 request signing (spec G-1218-shopee-api v3 §6.7).

Lowercase hex HMAC-SHA256 under the app's partner key over:

- public APIs (``auth/token/get``, ``auth/access_token/get``): ``partner_id + path + timestamp``;
- shop APIs: ``partner_id + path + timestamp + access_token + shop_id``.

The timestamp is Unix seconds and is valid for 5 minutes. Doc:
https://open.shopee.com/developer-guide/20 ("Signature").
"""

from __future__ import annotations

import hashlib
import hmac


def sign(partner_key: str, base_string: str) -> str:
    """Lowercase hex HMAC-SHA256 of ``base_string`` under ``partner_key``."""
    if not partner_key:
        raise ValueError("Refusing to sign with an empty partner key")
    return hmac.new(partner_key.encode(), base_string.encode(), hashlib.sha256).hexdigest()


def public_base_string(partner_id: int, path: str, timestamp: int) -> str:
    return f"{partner_id}{path}{timestamp}"


def shop_base_string(
    partner_id: int, path: str, timestamp: int, access_token: str, shop_id: int
) -> str:
    return f"{partner_id}{path}{timestamp}{access_token}{shop_id}"


def sign_public(partner_id: int, partner_key: str, path: str, timestamp: int) -> str:
    return sign(partner_key, public_base_string(partner_id, path, timestamp))


def sign_shop(
    partner_id: int,
    partner_key: str,
    path: str,
    timestamp: int,
    access_token: str,
    shop_id: int,
) -> str:
    return sign(partner_key, shop_base_string(partner_id, path, timestamp, access_token, shop_id))
