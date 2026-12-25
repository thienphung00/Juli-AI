"""``market_upload_raw``'s repository: lives at L0 since w4-r4 (D646 / D655), beside its
Connector callers in ``services/ingest/market_raw``; re-exported here."""

from __future__ import annotations

from juli_backend.services.ingest.market_raw import MarketUploadRawRepo

__all__ = ["MarketUploadRawRepo"]
