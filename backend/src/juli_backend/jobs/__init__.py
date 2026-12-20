"""Jobs (v7 s6.2): the Celery app, the per-shop chain, the worker guards.

Task modules of other modules stay in ``workers/tasks`` (registered by its ``__init__``).
Kept empty so importing a shim or a submodule pulls nothing else.
"""
