"""An alias of ``juli_backend.services.sample_shop.generator`` (moved there in b5).

The worker's nightly reload runs the same code as this CLI. This name is the same module object,
so a test that patches ``scripts.sample_shop.generator`` patches what the loader calls.
"""

import sys

from juli_backend.services.sample_shop import generator as _moved

sys.modules[__name__] = _moved
