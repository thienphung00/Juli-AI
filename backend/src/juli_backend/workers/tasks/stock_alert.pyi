"""Types of the ``stock_alert`` shim: what the moved module defines.

The module is ``juli_backend.domains.stock_alert.workers.stock_alert``.
"""

from juli_backend.domains.stock_alert.workers.stock_alert import (
    STOCK_ALERT_TASK as STOCK_ALERT_TASK,
)
from juli_backend.domains.stock_alert.workers.stock_alert import (
    stock_alert_daily as stock_alert_daily,
)
