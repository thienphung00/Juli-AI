"""Shim (split Phase 2, D453; removed in Phase 5): moved to
``juli_backend.domains.stock_alert.services.stock_basis``.

``sys.modules`` aliases the old name, so a patch by the old dotted string hits the live code.
"""

import sys
from typing import TYPE_CHECKING

from juli_backend.domains.stock_alert.services import stock_basis as _moved

if TYPE_CHECKING:  # what type checkers see of the alias below
    from juli_backend.domains.stock_alert.services.stock_basis import *  # noqa: F403
    from juli_backend.domains.stock_alert.services.stock_basis import naive_utc  # noqa: F401

sys.modules[__name__] = _moved
