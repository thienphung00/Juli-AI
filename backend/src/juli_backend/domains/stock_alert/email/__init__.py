"""Stock alert e-mail (ETL-M8, D461): compose, mail, recipients, signed links, the send flow.

A surface over the stock alert domain: it reads the computed day only through
``domains/stock_alert/facade.py`` (``[forbidden.stock_alert_email]``), and nothing in the domain
outside this package imports it. Later (W3+) the package moves to ``surfaces/`` with one move.
"""
