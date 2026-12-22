"""Market tables (internals).

The ``juli_backend.models`` package imports :mod:`.market` in its own ``__init__``, so it must
finish initialising first; importing it here keeps the order the same when the entry point is
this domain path.
"""

import importlib

importlib.import_module("juli_backend.models")
