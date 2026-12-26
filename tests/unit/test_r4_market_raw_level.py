"""Raw market intake lives at L0 (w4-r4 GAP-market-upward-imports, D646 / D655).

``services/ingest`` (L0) imported the raw-intake constants, the ``market_upload_raw`` model and
``store_raw`` from ``features/market/facade`` (L4): three upward imports. They now live in
``juli_backend/ingest/market_raw_model.py`` (the table and its constants: sqlalchemy and
``orm_base`` only, so the model layer loads it without ``services.ingest``'s package init) and
``services/ingest/market_raw.py`` (repository and ``store_raw``). ``features.market`` keeps the
old names (its models and repository re-export them, and ``services.raw_intake`` is a
``sys.modules`` alias, so a patch by the old dotted string still hits the live code).
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BE = REPO / "backend/src/juli_backend"
INGEST = ("market.py", "shopeeanalytics_market.py", "shopeeanalytics_keyword.py")


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
    return found


def test_ingest_imports_no_market_facade() -> None:
    for name in INGEST:
        mods = _imports(BE / "services/ingest" / name)
        assert "juli_backend.features.market.facade" not in mods, name


def test_market_raw_imports_nothing_above_l0() -> None:
    mods = {m for m in _imports(BE / "services/ingest/market_raw.py") if m.startswith("juli_")}
    above = {m for m in mods if m.startswith(("juli_backend.features", "juli_backend.models"))}
    assert above == set()


def test_model_module_imports_only_sqlalchemy_and_orm_base() -> None:
    mods = _imports(BE / "ingest/market_raw_model.py") - {"__future__"}
    ours = {m for m in mods if m.startswith("juli_")}
    assert ours == {"juli_backend.orm_base"}
    assert all(m.startswith(("sqlalchemy", "juli_")) or "." not in m for m in mods)


def test_old_names_are_the_l0_objects() -> None:
    from juli_backend.features.market import facade
    from juli_backend.features.market.models import market as models
    from juli_backend.features.market.repositories import raw_uploads
    from juli_backend.features.market.services import raw_intake
    from juli_backend.ingest import market_raw_model
    from juli_backend.services.ingest import market_raw

    assert raw_intake is market_raw
    assert facade.raw_intake is market_raw
    assert models.MarketUploadRaw is market_raw.MarketUploadRaw
    assert facade.MarketUploadRaw is market_raw.MarketUploadRaw
    assert raw_uploads.MarketUploadRawRepo is market_raw.MarketUploadRawRepo
    assert models.RAW_SOURCES == market_raw.RAW_SOURCES
    assert market_raw.MarketUploadRaw is market_raw_model.MarketUploadRaw
    assert market_raw_model.MarketUploadRaw.__tablename__ == "market_upload_raw"
