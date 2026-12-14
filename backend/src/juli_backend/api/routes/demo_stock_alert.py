"""Shim (split Phase 2, D453; removed in Phase 5): moved to
``juli_backend.domains.stock_alert.api.demo_stock_alert``.

``sys.modules`` aliases the old name, so a patch by the old dotted string hits the live code.
"""

import sys
from typing import TYPE_CHECKING

from juli_backend.domains.stock_alert.api import demo_stock_alert as _moved

if TYPE_CHECKING:  # what type checkers see of the alias below
    from juli_backend.domains.stock_alert.api.demo_stock_alert import *  # noqa: F403

sys.modules[__name__] = _moved
