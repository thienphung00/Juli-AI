"""Stock alert tables (split Phase 2).

``juli_backend.models`` (the shared registry) imports these tables through its shim, and
``stock_alert.py`` imports ``juli_backend.models.ingest``. Loading the registry here first, before
``stock_alert.py`` starts, gives a cold import the same order as before the move; otherwise the
registry re-enters a half-built ``stock_alert`` (ImportError on ``ShopeeSkuTracking``).
"""

import importlib

importlib.import_module("juli_backend.models.ingest")
