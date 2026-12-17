"""Old path of the ops role switch (R1, D484 Q1): a shim, same objects as ``core.ops_access``.

New code imports ``juli_backend.core.ops_access``; ``tests/unit/test_core_ops_access.py``
blocks new importers of this path (ratchet) until the shims are removed after Wave C. Names
are looked up here at call time by a few callers (``from ... import is_sqlite`` inside a
function), so a test may still patch them on this module.
"""

from __future__ import annotations

from juli_backend.core.ops_access import (
    OPS_ROLE,
    OpsRoleBlock,
    OpsRoleMissing,
    is_sqlite,
    ops_role,
)

__all__ = [
    "OPS_ROLE",
    "OpsRoleBlock",
    "OpsRoleMissing",
    "is_sqlite",
    "ops_role",
]
