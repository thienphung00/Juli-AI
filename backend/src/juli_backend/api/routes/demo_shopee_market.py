"""Shim (split Phase 2, D453; removed in Phase 5): moved to
``juli_backend.domains.market_forecast.api.demo_shopee_market``.

``sys.modules`` aliases the old name, so a patch by the old dotted string hits the live code.
"""

import sys

from juli_backend.domains.market_forecast.api import demo_shopee_market as _moved

sys.modules[__name__] = _moved
