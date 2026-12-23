"""Parse the ShopeeAnalytics market-tool CSV export (ETL-I1, D493; shape probe 2026-12-23).

The owner exports it in their own browser; Juli's servers never fetch the site (ADR-119).

- UTF-8, usually with a BOM (dropped); comma-delimited, a field holding a comma is quoted.
- Plain numbers: no thousands separators, ``.`` for decimals. A cell that is not a plain number
  is refused with its row and column, never guessed.
- **A blank cell is NULL, never 0** (ADR-119); a written 0 stays 0, with one exception:
  :func:`untracked_history_is_null` -- on a row the site has never tracked (``Ngày theo dõi``
  = 0) the history-derived fields read 0 but are unknown, so they are NULL (correction 4,
  t4 platform capture 2026-12-23: the site's API reports the same rows with zero history).
- Text cells are stored whole, as given (only surrounding spaces are dropped; the upload body's
  size limit bounds the file). ``Shop`` is kept as given (a shop-type suffix such as
  ``(Cửa hàng chính hãng)`` included: ETL-I2/I3 interpret it). ``Link sản phẩm`` gives the
  platform shop and item ids.
- The file has no collected date and no keyword: they come from the upload form, with the file
  name ``thi-truong-<slug>-<YYYY-MM-DD>.csv`` as the fallback. No date anywhere is refused;
  it is never today.
- The header must be the known columns. An unknown column or a missing REQUIRED one (title,
  shop, link) is refused naming them; a missing number column is stored as NULL (G-NOBLOCK).
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import PurePosixPath
from typing import Any

from juli_backend.features.market.services.keywords.collection import normalize_keyword

#: Export header -> stored key, in the export's order. No key contains a privacy-forbidden
#: fragment (``payload_allowlist.FORBIDDEN_KEY_FRAGMENTS``: ``name`` ...).
TEXT_COLUMNS: dict[str, str] = {
    "Tên sản phẩm": "title",
    "Shop": "shop",
    "Link sản phẩm": "link",
}
NUMBER_COLUMNS: dict[str, str] = {
    "Giá hiện tại (đ)": "price",
    "Đã bán 30 ngày": "sold_30d",
    "Doanh thu 30 ngày (đ)": "revenue_30d",
    "Đánh giá": "rating",
    "Ngày theo dõi": "days_tracked",
    "Hoa hồng (%)": "commission_pct",
    "Nhịp bán (lần)": "sales_rhythm",
    "Biến động giá (%)": "price_change_pct",
}
COLUMNS: dict[str, str] = {**TEXT_COLUMNS, **NUMBER_COLUMNS}
REQUIRED: tuple[str, ...] = tuple(TEXT_COLUMNS)
#: Every key a parsed row carries (the two ids come from the link).
ROW_KEYS: tuple[str, ...] = (
    "title",
    "shop",
    "link",
    "platform_shop_id",
    "platform_item_id",
    *NUMBER_COLUMNS.values(),
)
#: The site exports at most 200 rows; this only bounds a wrong file.
MAX_ROWS = 5000

#: Fields the site derives from its tracking history. ``days_tracked`` itself is a real count
#: and stays as written (0 included).
HISTORY_FIELDS: tuple[str, ...] = ("price_change_pct", "sales_rhythm")

_PLAIN_NUMBER = re.compile(r"-?\d+(\.\d+)?")
_PRODUCT_LINK = re.compile(r"^https?://(?:www\.)?shopee\.vn/product/(\d+)/(\d+)(?:[/?#].*)?$")
_FILE_NAME = re.compile(r"^thi-truong-(?:(?P<slug>.+)-)?(?P<day>\d{4}-\d{2}-\d{2})\.csv$")


class MarketCsvError(ValueError):
    """The file is not a market-tool export; names the columns or the rows."""

    def __init__(
        self,
        errors: list[str],
        *,
        missing: list[str] | None = None,
        unexpected: list[str] | None = None,
    ) -> None:
        super().__init__("; ".join(errors[:5]))
        self.errors = errors
        self.missing = missing or []
        self.unexpected = unexpected or []


class MissingCollectedOn(ValueError):
    """Neither the form nor the file name gives the collected date."""


@dataclass(frozen=True)
class UploadMeta:
    collected_on: date
    keyword: str | None = field(default=None)


def _number(cell: str) -> int | float | None:
    cleaned = cell.strip()
    if not cleaned:
        return None
    if not _PLAIN_NUMBER.fullmatch(cleaned):
        raise ValueError(cleaned)
    return float(cleaned) if "." in cleaned else int(cleaned)


def untracked_history_is_null(row: dict[str, Any]) -> dict[str, Any]:
    """Untracked row -> its history-derived fields are NULL.

    The site writes 0 for ``Biến động giá (%)`` (and leaves ``Nhịp bán`` blank) on a listing it
    has tracked for 0 days: there is no history, so the value is unknown, not "no change". A
    tracked row (``days_tracked`` > 0) keeps a written 0, which is a real value. A row whose
    ``days_tracked`` is itself missing is left as written.
    """
    if row.get("days_tracked") == 0:
        for key in HISTORY_FIELDS:
            row[key] = None
    return row


def _check_header(header: list[str]) -> None:
    names = [h.strip() for h in header]
    unexpected = [h for h in names if h not in COLUMNS]
    missing = [h for h in REQUIRED if h not in names]
    duplicated = sorted({h for h in names if names.count(h) > 1})
    if unexpected or missing or duplicated:
        errors = []
        if missing:
            errors.append(f"missing columns: {', '.join(missing)}")
        if unexpected:
            errors.append(f"unknown columns: {', '.join(unexpected)}")
        if duplicated:
            errors.append(f"repeated columns: {', '.join(duplicated)}")
        raise MarketCsvError(errors, missing=missing, unexpected=unexpected + duplicated)


def parse_csv(text: str) -> list[dict[str, Any]]:
    """Every data row as a dict with all of :data:`ROW_KEYS` (absent or blank -> ``None``)."""
    reader = csv.reader(io.StringIO(text.lstrip("﻿"), newline=""))
    header = next(reader, None)
    if not header or not any(h.strip() for h in header):
        raise MarketCsvError(["the file is empty"])
    _check_header(header)
    keys = [COLUMNS[h.strip()] for h in header]
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    for line_no, cells in enumerate(reader, start=2):
        if not any(c.strip() for c in cells):
            continue
        if len(rows) >= MAX_ROWS:
            raise MarketCsvError([f"at most {MAX_ROWS} rows per upload"])
        if len(cells) != len(keys):
            errors.append(f"row {line_no}: {len(cells)} cells, the header has {len(keys)}")
            continue
        row: dict[str, Any] = dict.fromkeys(ROW_KEYS)
        for header_name, key, cell in zip(header, keys, cells, strict=True):
            if key in TEXT_COLUMNS.values():
                row[key] = cell.strip() or None
                continue
            try:
                row[key] = _number(cell)
            except ValueError:
                errors.append(f"row {line_no}: {header_name.strip()}: not a plain number")
        match = _PRODUCT_LINK.match(row["link"] or "")
        if match:
            row["platform_shop_id"], row["platform_item_id"] = match.group(1), match.group(2)
        rows.append(untracked_history_is_null(row))
    if errors:
        raise MarketCsvError(errors)
    if not rows:
        raise MarketCsvError(["the file has a header and no rows"])
    return rows


def resolve_meta(
    file_name: str | None, *, keyword: str | None, collected_on: date | None
) -> UploadMeta:
    """The form's keyword and date win; the file name fills what the form leaves out."""
    slug: str | None = None
    named_day: date | None = None
    match = _FILE_NAME.match(PurePosixPath(file_name or "").name)
    if match:
        slug = match.group("slug")
        try:
            named_day = date.fromisoformat(match.group("day"))
        except ValueError:
            named_day = None
    day = collected_on or named_day
    if day is None:
        raise MissingCollectedOn("no collected date in the form or the file name")
    word = normalize_keyword(keyword or "") or normalize_keyword((slug or "").replace("-", " "))
    return UploadMeta(collected_on=day, keyword=word or None)


def blank_cells(rows: list[dict[str, Any]]) -> dict[str, int]:
    """How many rows have no value for each number column (counts only, for the audit)."""
    counts = {key: sum(1 for r in rows if r.get(key) is None) for key in NUMBER_COLUMNS.values()}
    return {key: n for key, n in counts.items() if n}
