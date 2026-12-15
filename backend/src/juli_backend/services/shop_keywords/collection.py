"""Compatibility shim (repo-split Phase 2, D453): same module object as the domain file below."""

import sys
from typing import TYPE_CHECKING

from juli_backend.domains.market_forecast.services.keywords import collection as _impl

if TYPE_CHECKING:  # what type checkers see of the alias below
    from juli_backend.domains.market_forecast.services.keywords.collection import *

sys.modules[__name__] = _impl
