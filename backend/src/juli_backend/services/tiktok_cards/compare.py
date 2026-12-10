"""Pure comparisons of what Juli wrote (or plans to write) with what TikTok shows (D420 F1 / F2).

A TikTok listing write carries up to four comparable fields (``tool_executions.payload_json``,
``runner.ledger.ToolExecutionRequestPayload``):

* ``title`` / ``description``: the text, compared as ``product_snapshots`` hashes it;
* ``price``: per SKU, the amount ``update_product_price`` sends, against TikTok's
  ``tax_exclusive_price`` (``product_history.normalize.skus_of`` ``list_price``). The agent's
  ledger row names the SKU by the run's opaque ``sku_ref`` (``price_update: [{sku_ref, amount,
  currency}]``; TikTok gets ``{"skus": [{"id": sku_refs[sku_ref], "price": {...}}]}``); the
  execution path stores that TikTok body as is. A ``sku_ref`` the run's own closed map holds
  (``agent.tools.product.sku_ref_map`` over the run's product read, B9) is that SKU's id. Each
  row's SKU is then resolved against the product's SKUs (:func:`resolve_sku`): a TikTok SKU id,
  else a seller SKU naming one SKU, else the single SKU of a one-SKU product written in one row;
  none of these -> undecidable;
* ``main_images``: the URI Juli's own ``upload_product_image`` returned (the executor's staged
  URI, kept in the payload's ``image_uri``), against the listing's cover (first main image).

Each field reads ``landed``, ``not_landed`` or ``undecidable`` (nothing to compare it with:
a SKU TikTok does not show, a listing with no images). The write's verdict: any field not
landed -> ``not_landed``; every field landed -> ``landed``; else ``undecidable`` (also for a
write with no comparable field and for an unreadable product).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from juli_backend.services.product_history.normalize import (
    ProductFields,
    field_value_hash,
    plain_decimal,
)

LANDED = "landed"
NOT_LANDED = "not_landed"
UNDECIDABLE = "undecidable"
VERDICTS: tuple[str, ...] = (LANDED, NOT_LANDED, UNDECIDABLE)

#: the listing fields a TikTok ``api`` card writes, in the ``external_changes`` names
FIELDS: tuple[str, ...] = ("title", "description", "main_images", "price")

#: the fields a card of each lever changes when nothing was drafted yet (Q114 / D420 F1); a card
#: with no lever (the legacy optimize card) drafts title and description
LEVER_FIELDS: Mapping[str | None, tuple[str, ...]] = {
    "title": ("title",),
    "description": ("description",),
    "cover_image": ("main_images",),
    None: ("title", "description"),
}

#: a stored outside value is cut to this many characters (a description can be long)
VALUE_MAX_CHARS = 200


def amount_text(value: Any) -> str | None:
    """A price amount in the snapshot's ``list_price`` form (``None`` when unreadable)."""
    if value is None or value == "":
        return None
    try:
        return plain_decimal(Decimal(str(value)))
    except (InvalidOperation, ValueError):
        return None


def _price_rows(prices: Any, sku_refs: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """Price rows of either stored shape: the ledger's ``[{sku_ref | sku_id, amount}]`` or
    TikTok's body ``{"skus": [{"id", "price": {"amount"}}]}`` (also as a bare list). A
    ``sku_ref`` the run's map holds becomes its TikTok SKU id."""
    refs = sku_refs or {}
    if isinstance(prices, Mapping):
        prices = prices.get("skus")
    if not isinstance(prices, list | tuple):
        return []
    rows = []
    for row in prices:
        if not isinstance(row, Mapping):
            continue
        price = row.get("price") if isinstance(row.get("price"), Mapping) else {}
        assert isinstance(price, Mapping)
        opaque = row.get("sku_ref")
        mapped = refs.get(str(opaque)) if opaque else None
        ref = row.get("sku_id") or row.get("id") or mapped or opaque or row.get("seller_sku")
        amount = row.get("amount")
        if amount is None:
            amount = price.get("tax_exclusive_price") or price.get("amount")
        rows.append({"sku_id": str(ref or ""), "amount": amount_text(amount)})
    return rows


def resolve_sku(
    ref: str, list_prices: Mapping[str, Any], skus: Sequence[Mapping[str, Any]], rows: int
) -> str | None:
    """The TikTok SKU id a written price row names: the id itself, else the one SKU whose
    ``seller_sku`` it is, else the only SKU of a one-SKU product written in one row."""
    if ref and ref in list_prices:
        return ref
    named = [str(s.get("sku_id")) for s in skus if ref and str(s.get("seller_sku") or "") == ref]
    if len(named) == 1:
        return named[0]
    if rows == 1 and len(list_prices) == 1:
        return next(iter(list_prices))
    return None


def wanted_of(
    payload: Mapping[str, Any], sku_refs: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """The comparable fields of one write's ``payload_json`` (or a card's stored target);
    ``sku_refs``: the writing run's closed ``sku_ref`` map, when known."""
    out: dict[str, Any] = {}
    for name in ("title", "description"):
        if payload.get(name) is not None:
            out[name] = str(payload[name])
    image = payload.get("image_uri") or payload.get("main_images")
    if isinstance(image, list | tuple):
        image = image[0] if image else None
    if isinstance(image, Mapping):
        image = image.get("uri")
    if image:
        out["main_images"] = str(image)
    rows = _price_rows(payload.get("price_update") or payload.get("price"), sku_refs)
    if rows:
        out["price"] = rows
    return out


def field_verdict(
    state: ProductFields, name: str, wanted: Any, skus: Sequence[Mapping[str, Any]] = ()
) -> str:
    """One field of a write against the listing TikTok shows (``skus``: the product's SKU rows,
    ``sku_id`` + ``seller_sku``, to resolve a price row's SKU)."""
    if name in ("title", "description"):
        current = state.field_hash(name)
        if current is None:
            return UNDECIDABLE
        return LANDED if field_value_hash(name, wanted) == current else NOT_LANDED
    if name == "main_images":
        if not state.image_uris:
            return UNDECIDABLE
        return LANDED if state.image_uris[0] == str(wanted) else NOT_LANDED
    if name == "price":
        verdicts = []
        for row in wanted:
            sku = resolve_sku(row["sku_id"], state.list_prices, skus, len(wanted))
            shown = None if sku is None else amount_text(state.list_prices.get(sku))
            if shown is None or row["amount"] is None:
                verdicts.append(UNDECIDABLE)
            else:
                verdicts.append(LANDED if shown == row["amount"] else NOT_LANDED)
        return combine(verdicts)
    return UNDECIDABLE


def combine(verdicts: list[str]) -> str:
    if not verdicts:
        return UNDECIDABLE
    if NOT_LANDED in verdicts:
        return NOT_LANDED
    return LANDED if all(v == LANDED for v in verdicts) else UNDECIDABLE


def compare(
    state: ProductFields | None,
    wanted: Mapping[str, Any],
    skus: Sequence[Mapping[str, Any]] = (),
) -> str:
    """The write's verdict (module docstring)."""
    if state is None or not wanted:
        return UNDECIDABLE
    return combine([field_verdict(state, name, value, skus) for name, value in wanted.items()])


def card_fields(lever_code: str | None, target: Mapping[str, Any]) -> tuple[str, ...]:
    """The listing fields an open card would change: its drafted / stored target's, else its
    lever's."""
    named = [name for name in FIELDS if name in target]
    return tuple(named) if named else LEVER_FIELDS.get(lever_code, ())


def _cut(text: str | None) -> str | None:
    return None if text is None else text[:VALUE_MAX_CHARS]


def shown_value(
    state: ProductFields,
    name: str,
    description: str | None,
    planned: Any = None,
    skus: Sequence[Mapping[str, Any]] = (),
) -> str | None:
    """What TikTok now shows for ``name``, as a short text the card displays: the title, the
    start of the description, the cover's URI, or the SKU prices (of the SKUs the card's
    ``planned`` price rows resolve to, all when none) joined by " / "."""
    if name == "title":
        return _cut(state.title)
    if name == "description":
        return _cut(description)
    if name == "main_images":
        return state.image_uris[0] if state.image_uris else None
    if name == "price":
        rows = list(planned or [])
        resolved = [resolve_sku(r["sku_id"], state.list_prices, skus, len(rows)) for r in rows]
        ids = [sku for sku in resolved if sku is not None] or sorted(state.list_prices)
        amounts = [amount_text(state.list_prices.get(sku)) for sku in ids]
        shown = [a for a in amounts if a is not None]
        return " / ".join(shown) if shown else None
    return None


def planned_value(name: str, value: Any) -> str | None:
    """Juli's planned value for ``name`` (from ``wanted_of``), as the card displays it."""
    if value is None:
        return None
    if name == "price":
        amounts = [row["amount"] for row in value if row.get("amount") is not None]
        return " / ".join(amounts) if amounts else None
    return _cut(str(value))
