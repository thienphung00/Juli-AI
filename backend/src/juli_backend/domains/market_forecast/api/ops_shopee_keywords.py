"""Shim (split Phase 2, D453; removed in Phase 5): moved to
``juli_backend.features.market.api.ops_shopee_keywords``.

``sys.modules`` aliases the old name, so a patch by the old dotted string hits the live code.
"""

import sys

from juli_backend.features.market.api import ops_shopee_keywords as _moved

sys.modules[__name__] = _moved
