"""Kernel ``ops_access`` (R1.K7): the ops role switch, pinned before and after the move."""

from __future__ import annotations

from juli_backend.core import ops_access as kernel


def test_ops_access_values_unchanged() -> None:
    assert kernel.OPS_ROLE == "juli_ops"
    missing = kernel.OpsRoleMissing("juli_app")
    assert isinstance(missing, RuntimeError)
    assert missing.role == "juli_app"
    assert str(missing) == "role 'juli_app' is not a member of juli_ops"
    assert missing.detail == "Thiếu quyền juli_ops cho database — chạy GRANT juli_ops TO juli_app."


def test_ops_access_shim_same_object() -> None:
    from juli_backend import services
    from juli_backend.services.ops import access as old_access

    names = ("OPS_ROLE", "OpsRoleMissing", "OpsRoleBlock", "ops_role", "is_sqlite")
    for name in names:
        assert getattr(old_access, name) is getattr(kernel, name), name
    # the ``services.ops`` package re-export is unchanged (R1.K7)
    assert services.ops.ops_role is kernel.ops_role
    assert services.ops.OpsRoleMissing is kernel.OpsRoleMissing
