"""Shim (split Phase 2, D453; removed in Phase 5): moved to
``juli_backend.domains.exports.services.report_sheets``.

``sys.modules`` aliases the old name, so a patch by the old dotted string hits the live code.
"""

import sys

from juli_backend.domains.exports.services import report_sheets as _moved

sys.modules[__name__] = _moved
