"""Shim (split Phase 2, D453; removed in Phase 5): moved to
``juli_backend.jobs.tasks.shop_chain``.

``sys.modules`` aliases the old name, so a patch by the old dotted string hits the live code.
"""

import sys

from juli_backend.jobs.tasks import shop_chain as _moved

sys.modules[__name__] = _moved
