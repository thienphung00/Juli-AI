"""The ``shopee_api`` adapter: Shopee Open API reads -> the ingest gateway (SAPI-R1).

Public surface: :func:`pull` (one job for one shop), :data:`JOBS`, :class:`PullOutcome`,
:data:`JOB_ENDPOINTS` (job -> app and endpoints). See ``MODULE.md``.
"""

from juli_backend.ingest.adapters.shopee_api.endpoints import JOB_ENDPOINTS, all_endpoints
from juli_backend.ingest.adapters.shopee_api.puller import (
    JOB_DATASETS,
    JOBS,
    PullOutcome,
    ShopeeCaller,
    pull,
)

__all__ = [
    "JOBS",
    "JOB_DATASETS",
    "JOB_ENDPOINTS",
    "PullOutcome",
    "ShopeeCaller",
    "all_endpoints",
    "pull",
]
