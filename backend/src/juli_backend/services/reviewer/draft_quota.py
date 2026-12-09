"""A reviewer's AI drafts (owner decisions #181, #52, #57).

Per reviewer ACCOUNT, per product, per draft type (title, cover, description on the sample shop;
content upload, content redraft and the first content draft after Duyệt on the TikTok sandbox):

- at most :data:`MAX_ATTEMPTS` model calls (a call that yields nothing is an attempt);
- a draft that succeeds ends the allowance.

A new reviewer account (``cli reset`` gives a new user id) starts with a fresh allowance. Each
attempt is one ``shop_rules`` row of the pinned shop (``rule_key`` per type, ``scope_ref`` =
``<account>:<product>:<n>``, ``n`` in 1..3), and a success one more (``…:ok``), so the table's
unique key holds the cap under concurrency. A claim first takes a transaction-scoped advisory
lock on (shop, type, account, product) and only then reads the taken slots, so a concurrent
claim waits for the first request's transaction to end and sees its success (s4 verifier F3):
one paid successful draft, never two. No migration; no seller rule reads these keys and the
data export leaves them out (:func:`is_quota_rule`). ``scripts.sample_shop --reset`` frees the
sample shop's rows with the rest of its rows.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime

from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.models import Product
from juli_backend.models.run_changes import ShopRule
from juli_backend.services.kpi_cache import data_version

TITLE = "title"
COVER = "cover"
DESCRIPTION = "description"
CONTENT_UPLOAD = "content_upload"
CONTENT_REDRAFT = "content_redraft"
#: the first content draft a Duyệt queues (#57)
CONTENT_DRAFT = "content_draft"
KINDS = (TITLE, COVER, DESCRIPTION, CONTENT_UPLOAD, CONTENT_REDRAFT, CONTENT_DRAFT)

#: model calls per product per draft type per reviewer account (#57)
MAX_ATTEMPTS = 3

RULE_PREFIX = "reviewer_draft_"
_DONE = "ok"
#: ``scope_ref`` is String(100): account hex (32) + ":" + product + ":" + suffix (≤ 2).
_MAX_REF = 60


def is_quota_rule(rule_key: str) -> bool:
    """A draft-limit row (never a seller's rule)."""
    return rule_key.startswith(RULE_PREFIX)


def _product_key(ref: str) -> str:
    if len(ref) <= _MAX_REF:
        return ref
    return "h" + hashlib.sha256(ref.encode()).hexdigest()[: _MAX_REF - 1]


def _scope(user_id: uuid.UUID, ref: str, suffix: str) -> str:
    return f"{user_id.hex}:{_product_key(ref)}:{suffix}"


def _rule_key(kind: str) -> str:
    assert kind in KINDS, kind
    return RULE_PREFIX + kind


async def product_ref(session: AsyncSession, shop_id: uuid.UUID, value: str | None) -> str:
    """The product a draft counts against: ``value`` when the shop has that product, else ``""``
    -- every upload naming no product of the shop shares that one allowance, so inventing ids
    buys nothing."""
    if not value:
        return ""
    found = await session.scalar(
        select(Product.id)
        .where(Product.shop_id == shop_id, Product.tiktok_product_id == value)
        .limit(1)
    )
    return value if found is not None else ""


async def _rows(
    session: AsyncSession, shop_id: uuid.UUID, kind: str, ref: str, user_id: uuid.UUID
) -> set[str]:
    prefix = _scope(user_id, ref, "")
    found = await session.scalars(
        select(ShopRule.scope_ref).where(
            ShopRule.shop_id == shop_id,
            ShopRule.rule_key == _rule_key(kind),
            func.substr(ShopRule.scope_ref, 1, len(prefix)) == prefix,
        )
    )
    return {value[len(prefix) :] for value in found}


async def used(
    session: AsyncSession, shop_id: uuid.UUID, kind: str, ref: str, *, user_id: uuid.UUID
) -> bool:
    """The account's allowance for this product and type is spent (a success, or every attempt)."""
    taken = await _rows(session, shop_id, kind, ref, user_id)
    return _DONE in taken or len(taken) >= MAX_ATTEMPTS


async def left(
    session: AsyncSession, shop_id: uuid.UUID, kind: str, ref: str, *, user_id: uuid.UUID
) -> int:
    """Attempts the account still has for this product and type (0 after a success)."""
    taken = await _rows(session, shop_id, kind, ref, user_id)
    return 0 if _DONE in taken else max(0, MAX_ATTEMPTS - len(taken))


async def _insert(
    session: AsyncSession,
    shop_id: uuid.UUID,
    kind: str,
    scope_ref: str,
    *,
    user_id: uuid.UUID,
    now: datetime,
) -> bool:
    try:
        async with session.begin_nested():
            session.add(
                ShopRule(
                    shop_id=shop_id,
                    rule_key=_rule_key(kind),
                    scope_ref=scope_ref,
                    value={"used_at": now.isoformat()},
                    set_by="seller",
                    set_by_user_id=user_id,
                    set_at=now,
                )
            )
    except IntegrityError:
        return False
    return True


async def _lock(
    session: AsyncSession, shop_id: uuid.UUID, kind: str, ref: str, user_id: uuid.UUID
) -> None:
    """Serialise the claims of one allowance for this transaction (Postgres only)."""
    if session.get_bind().dialect.name != "postgresql":
        return
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
        {"k": f"reviewer_draft:{shop_id}:{_rule_key(kind)}:{_scope(user_id, ref, '')}"},
    )


async def claim(
    session: AsyncSession,
    shop_id: uuid.UUID,
    kind: str,
    ref: str,
    *,
    user_id: uuid.UUID,
    now: datetime,
) -> int | None:
    """Take the next attempt (no commit): its number, or None when the allowance is spent.

    Holds the (shop, type, account, product) lock until the caller's transaction ends -- through
    the model call when the caller makes it in the same transaction -- so a second claim reads
    the first one's outcome, never a stale count."""
    await _lock(session, shop_id, kind, ref, user_id)
    taken = await _rows(session, shop_id, kind, ref, user_id)
    if _DONE in taken:
        return None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        if str(attempt) in taken:
            continue
        if await _insert(
            session, shop_id, kind, _scope(user_id, ref, str(attempt)), user_id=user_id, now=now
        ):
            return attempt
    return None


async def succeeded(
    session: AsyncSession,
    shop_id: uuid.UUID,
    kind: str,
    ref: str,
    *,
    user_id: uuid.UUID,
    now: datetime,
) -> None:
    """The draft succeeded: the allowance ends (no commit)."""
    await _insert(session, shop_id, kind, _scope(user_id, ref, _DONE), user_id=user_id, now=now)


async def release(
    session: AsyncSession,
    shop_id: uuid.UUID,
    kind: str,
    ref: str,
    attempt: int,
    *,
    user_id: uuid.UUID,
) -> None:
    """Give an attempt back when no model call was made (the model is off). No commit."""
    await session.execute(
        delete(ShopRule).where(
            ShopRule.shop_id == shop_id,
            ShopRule.rule_key == _rule_key(kind),
            ShopRule.scope_ref == _scope(user_id, ref, str(attempt)),
        )
    )
    data_version.bump_after_commit(session, shop_id)  # B8: a Core delete the ORM watch cannot see


__all__ = [
    "CONTENT_DRAFT",
    "CONTENT_REDRAFT",
    "CONTENT_UPLOAD",
    "COVER",
    "DESCRIPTION",
    "KINDS",
    "MAX_ATTEMPTS",
    "RULE_PREFIX",
    "TITLE",
    "claim",
    "is_quota_rule",
    "left",
    "product_ref",
    "release",
    "succeeded",
    "used",
]
