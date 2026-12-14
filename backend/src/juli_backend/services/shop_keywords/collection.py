"""Compatibility shim (repo-split Phase 2, D453): same module object as the domain file below."""

import sys

from juli_backend.domains.market_forecast.services.keywords import collection as _impl

sys.modules[__name__] = _impl
