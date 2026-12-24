"""``market_upload_raw``: the raw (L0) market uploads (ETL-I1).

Public lane, no ``shop_id``: the repository extends :class:`SessionRepo`, not
``ShopScopedRepo``. The table is Ops-only, so the caller runs these statements under
``ops_role``. It borrows the session and never commits (``repositories/_base.py``).
"""

from __future__ import annotations

from sqlalchemy import select

from juli_backend.features.market.models.market import MarketUploadRaw
from juli_backend.repositories._base import SessionRepo


class MarketUploadRawRepo(SessionRepo):
    async def find_by_hash(self, source: str, file_sha256: str) -> MarketUploadRaw | None:
        """The earlier upload of this very file, or ``None``."""
        return await self._one_or_none(
            select(MarketUploadRaw).where(
                MarketUploadRaw.source == source, MarketUploadRaw.file_sha256 == file_sha256
            )
        )

    async def add(self, row: MarketUploadRaw) -> MarketUploadRaw:
        """Stage and flush one upload; a second insert of the same file raises
        ``IntegrityError`` (the unique key), which the caller turns into a lookup."""
        return await self._add(row)
