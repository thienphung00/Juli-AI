"""The synthetic Shopee sample shop ("Dữ liệu mẫu", P100 Session 2): its catalogue and the
seeding of its Quyết định cards, shared by the CLI (``scripts/sample_shop``), the worker's nightly
reload (``reload``) and the API.

``catalog`` -- the six synthetic products, the reserved ``shopee_shop_id`` range, the decision
seeds' constants. ``seed`` -- the decision cards (Đề xuất / Đang thực hiện / Đo lường) made through
the app's own services. Contract ``fasttrack/contracts/p100-s2-demo.md``.
"""
