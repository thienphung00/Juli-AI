"""Compatibility shim (repo-split Phase 2, D453): same module object as the domain file below."""

import sys
from typing import TYPE_CHECKING

from juli_backend.domains.market_forecast.services.forecast import triggers as _impl

if TYPE_CHECKING:  # what type checkers see of the alias below
    from juli_backend.domains.market_forecast.services.forecast.triggers import *
    from juli_backend.domains.market_forecast.services.forecast.triggers import (
        VALUE_DAYS as VALUE_DAYS,
    )
    from juli_backend.domains.market_forecast.services.forecast.triggers import (
        detect_opportunities as detect_opportunities,
    )

sys.modules[__name__] = _impl
