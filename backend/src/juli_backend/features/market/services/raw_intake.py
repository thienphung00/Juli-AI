"""Shim (w4-r4, D646 / D655): moved to ``juli_backend.services.ingest.market_raw`` (L0).

``sys.modules`` aliases the old name, so a patch by the old dotted string hits the live code.
"""

import sys

from juli_backend.services.ingest import market_raw as _moved

sys.modules[__name__] = _moved
