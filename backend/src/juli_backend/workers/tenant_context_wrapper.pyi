"""Types of the shim: what the moved module defines.

The module is ``juli_backend.jobs.tenant_context_wrapper``.
"""

from juli_backend.jobs.tenant_context_wrapper import (
    TenantContextTaskError as TenantContextTaskError,
)
from juli_backend.jobs.tenant_context_wrapper import logger as logger
from juli_backend.jobs.tenant_context_wrapper import (
    resolve_task_tenant_context as resolve_task_tenant_context,
)
from juli_backend.jobs.tenant_context_wrapper import (
    task_with_tenant_context as task_with_tenant_context,
)
