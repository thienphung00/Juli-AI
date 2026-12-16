"""Cross-cutting core utilities and the kernel X (D459, D461).

Kernel modules (pure, no business meaning; import them by module, e.g.
``from juli_backend.core.money import ZERO``):

- ``core.money``: VND rounding, ``safe_div`` / ``rate_div``, ``opt_decimal`` / ``dec_or_zero``.
- ``core.windows``: the calendar ``Window`` and ``resolve_window``.
- ``core.ops_access``: the ``juli_ops`` role switch around ops-table work.

Nothing is imported eagerly here, so importing ``juli_backend.core.config`` stays as cheap
as before. ``core`` imports only ``database``, ``models`` and ``repositories``
(``.importlinter.toml``).
"""
