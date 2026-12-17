"""Facts library (L1): the one definition of a fact the rest of the code reads (R1, D461).

``order_status`` (what an order status means), ``anchor`` (the last complete day every screen
ends on), ``stock_history`` (the stock history writer) and ``calendar`` (the sale-day calendar
reader, D470). Imports only ``core``, ``models``, ``repositories`` and ``database``; never
``services`` (``tests/unit/test_facts_order_status.py`` checks it).
"""
