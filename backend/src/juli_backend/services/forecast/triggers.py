"""Shim (split Phase 2, D453; removed in Phase 5): moved to
``juli_backend.domains.market_forecast.services.forecast.triggers``.

``sys.modules`` aliases the old name, so a patch by the old dotted string hits the live code.
"""

import sys

from juli_backend.domains.market_forecast.services.forecast import triggers as _moved

sys.modules[__name__] = _moved
