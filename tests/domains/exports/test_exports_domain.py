"""Exports moved to ``juli_backend.domains.exports`` (split Phase 2, Wave C, ETL-M13, D453).

Every old import path is a ``sys.modules`` alias of the moved module, the facade exports the
builders, the report collectors read stock alert through its facade only, the
``[forbidden.exports]`` contract exists, and the Excel cell values did not change (G-REAL).
"""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import sys
import tomllib
from pathlib import Path

import pytest
from openpyxl import load_workbook

from tests.unit.test_p100_exports import _data, _kh_data

REPO = Path(__file__).resolve().parents[3]
NEW = "juli_backend.domains.exports"
OLD = "juli_backend.services.exports"
MODULES = (
    "_cached_values", "_style", "collect", "ke_hoach_xlsx", "notes_sheet", "profit_bridge",
    "report_calc", "report_sheets", "sku", "tong_quan_xlsx",
)  # fmt: skip
MOVED: dict[str, str] = {f"{OLD}.{m}": f"{NEW}.services.{m}" for m in MODULES}

#: cell values of the two reports built from the shared fixtures, taken at the base commit
#: (before the move): sheets, non-empty cell count and the digest of every (coordinate, value)
# tong_quan re-pinned by w4-r3 gap 1 (Ưu đãi out of Tổng chi phí): exactly four cells moved,
# the cost note (Ghi chú B11) and the Đối chiếu row (Tổng quan A20, B20, D20:
# "DT thực − Tổng chi phí").
# Re-pinned 2026-12-28 (GAP-walk-n1..n3, one gold commission): only the Ghi chú source column
# moved (C8, C10, C11, C14, C17 name "Quyết toán Shopee" for the affiliate commission, not the
# affiliate order lines); no figure cell changed.
GOLDEN = {
    "tong_quan": (9, 661, "99170716bcfff9ad1d519f585389991a370520ff4b1f000576fa366c092ea29a"),
    "ke_hoach": (6, 319, "a0ac6e622f54bdfaa8bbc57d9ecba211936cccd39fb50d42bd1b13d73a1cdb8a"),
}


@pytest.mark.parametrize(("old", "new"), sorted(MOVED.items()))
def test_the_old_path_is_the_moved_module(old: str, new: str) -> None:
    moved = importlib.import_module(new)

    assert importlib.import_module(old) is moved
    assert sys.modules[old] is moved
    assert moved.__name__ == new


def test_the_old_package_is_still_a_plain_package() -> None:
    old = importlib.import_module(OLD)

    assert old.__name__ == OLD
    assert importlib.import_module(f"{NEW}.services").__name__ == f"{NEW}.services"


def test_a_patch_by_old_dotted_string_hits_the_live_code(monkeypatch: pytest.MonkeyPatch) -> None:
    from juli_backend.domains.exports.services import collect

    sentinel = object()
    monkeypatch.setattr("juli_backend.services.exports.collect.collect_tong_quan", sentinel)

    assert collect.collect_tong_quan is sentinel


def test_the_facade_exports_what_other_modules_use() -> None:
    facade = importlib.import_module(f"{NEW}.facade")

    for name in ("collect", "ke_hoach_xlsx", "tong_quan_xlsx"):
        assert getattr(facade, name) is importlib.import_module(f"{NEW}.services.{name}")
    assert sorted(facade.__all__) == ["collect", "ke_hoach_xlsx", "tong_quan_xlsx"]


def test_collect_reads_stock_alert_through_its_facade_only() -> None:
    """A2: no import of a stock_alert internal or old path in the exports domain."""
    bad: list[str] = []
    for path in (REPO / "backend/src/juli_backend/domains/exports").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for needle in (
            "juli_backend.services.stock_alert",
            "juli_backend.domains.stock_alert.services",
            "juli_backend.domains.stock_alert.models",
            "juli_backend.models.stock_alert",
        ):
            if needle in text:
                bad.append(f"{path.name}: {needle}")
    assert bad == []
    collect = importlib.import_module(f"{NEW}.services.collect")
    from juli_backend.domains.stock_alert import facade as stock

    assert collect.stock_data is stock.data
    assert collect.stock_forecast is stock.forecast


def test_the_forbidden_contract_is_declared() -> None:
    data = tomllib.loads((REPO / ".importlinter.toml").read_text(encoding="utf-8"))
    block = data["forbidden"]["exports"]

    assert block["domain"] == NEW
    assert f"{NEW}.services" in block["internals"]
    assert OLD in block["internals"] or f"{OLD}.collect" in block["internals"]


def _digest(data: bytes) -> tuple[int, int, str]:
    wb = load_workbook(io.BytesIO(data))
    sheets = [
        [
            ws.title,
            [
                [c.coordinate, repr(c.value)]
                for r in ws.iter_rows()
                for c in r
                if c.value is not None
            ],
        ]
        for ws in wb.worksheets
    ]
    digest = hashlib.sha256(json.dumps(sheets, ensure_ascii=False).encode()).hexdigest()
    return len(sheets), sum(len(s[1]) for s in sheets), digest


def test_excel_cell_values_are_identical_before_and_after_the_move() -> None:
    """A3 / G-REAL: both reports, built by the moved builders, match the cells taken at base."""
    from juli_backend.domains.exports.services import ke_hoach_xlsx, tong_quan_xlsx

    assert _digest(tong_quan_xlsx.build_bytes(_data())) == GOLDEN["tong_quan"]
    assert _digest(ke_hoach_xlsx.build_bytes(_kh_data())) == GOLDEN["ke_hoach"]
