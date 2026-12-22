"""Ingest adapters (target layout, G-1217-etl-two-platform v7 §6.2, D505).

``adapters/<source>/``: a server-side source that turns a platform's answers into the ingest
gateway's dataset rows (``services/ingest/gateway.ingest``). The gateway stays the one writer of
the canonical tables; an adapter maps fields and never computes a metric.
"""
