"""Shim (split Phase 2, D453; removed in Phase 5): moved to
``juli_backend.domains.stock_alert.services.unsubscribe``.

``sys.modules`` aliases the old name, so a patch by the old dotted string hits the live code.
"""

import sys
from typing import TYPE_CHECKING

from juli_backend.domains.stock_alert.services import unsubscribe as _moved

if TYPE_CHECKING:  # what type checkers see of the alias below
    from juli_backend.domains.stock_alert.services.unsubscribe import *  # noqa: F403

sys.modules[__name__] = _moved
