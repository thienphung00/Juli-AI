"""Market side of the Từ khóa board (collection format, public metrics, the board).

Seeds, roles, decompose and the model call stay in ``services/shop_keywords`` (module 7). That
package's ``__init__`` re-exports from this one, so it must initialise first when the entry
point is this domain path.
"""

import importlib

importlib.import_module("juli_backend.services.shop_keywords")
