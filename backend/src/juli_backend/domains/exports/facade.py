"""Exports: the only module other modules may import (``[forbidden.exports]``).

What outside code uses today: the report routes of the shop analytics API (``collect`` reads every
number through the app's services, the two ``*_xlsx`` builders write the workbooks) and
``scripts/exports``. The consumers still import the old paths (shims) until Phase 5, then move
here. Exports read stock alert through ``domains/stock_alert/facade.py`` only.
"""

from __future__ import annotations

from juli_backend.domains.exports.services import collect, ke_hoach_xlsx, tong_quan_xlsx

__all__ = ["collect", "ke_hoach_xlsx", "tong_quan_xlsx"]
