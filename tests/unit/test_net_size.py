"""ETL-I3 (D600): one net-size parser in the kernel, ``core.net_size``.

``net_size_from_name`` reads a listing name's net size (ml / l / g / kg / mg / oz / cm / mm / m,
then a count such as "30 viên") into one canonical form, so two sellers who write the same size
differently land in one product group (D597: each size is its own product). ``decompose.py``
reads its size facets through the same kernel: there is no second size reader and no second
folding. Its own tests (``tests/domains/market_forecast/test_shopee_keywords.py`` and the other
decompose callers) are the proof that its behaviour did not change. Invented names only.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from juli_backend.core import net_size
from juli_backend.services.shop_keywords import decompose

REPO = Path(__file__).resolve().parents[2]
KERNEL = REPO / "backend/src/juli_backend/core/net_size.py"
DECOMPOSE = REPO / "backend/src/juli_backend/services/shop_keywords/decompose.py"


@pytest.mark.parametrize(
    ("name", "size"),
    [
        ("Nước rửa chén Mẫu A 500ml", "500ml"),
        ("Nước rửa chén Mẫu A 500 ML hương chanh", "500ml"),
        ("Nước giặt Mẫu B 1,5l", "1500ml"),
        ("Nước giặt Mẫu B 1.5 lít", "1500ml"),
        ("Nước giặt Mẫu B 2L", "2000ml"),
        ("Bột giặt Mẫu C 1kg", "1000g"),
        ("Bột giặt Mẫu C 1000g", "1000g"),
        ("Bột giặt Mẫu C 0,5 kg", "500g"),
        ("Hạt Mẫu D 250gr", "250g"),
        ("Serum Mẫu E 30 ml", "30ml"),
        ("Viên uống Mẫu F 60 viên", "60 viên"),
        ("Khăn giấy Mẫu G 10 cuộn", "10 cuộn"),
        ("Màng bọc Mẫu H 30cm x 100m", "30cm"),
    ],
)
def test_the_kernel_reads_a_net_size_into_one_canonical_form(name, size):
    assert net_size.net_size_from_name(name) == size


@pytest.mark.parametrize(
    "name",
    [
        None,
        "",
        "Găng tay cao su Mẫu A",
        "Combo 3 hộp găng tay",  # a pack count is not a net size
        "Set 2 chai",
        "Bộ 3 hộp",
        "Kem Mẫu B 2026",  # a year is not a size
        "Kem Mẫu B x3",  # a multiplier is not a size
    ],
)
def test_a_name_without_a_size_gives_none(name):
    assert net_size.net_size_from_name(name) is None


def test_a_metric_size_wins_over_a_count_in_the_same_name():
    assert net_size.net_size_from_name("Combo 2 chai Nước rửa Mẫu A 750ml") == "750ml"
    assert net_size.net_size_from_name("Viên rửa Mẫu A 30 viên 500g") == "500g"


def test_same_size_written_two_ways_is_one_value():
    a = net_size.net_size_from_name("Nước giặt MẪU B 1L chính hãng")
    b = net_size.net_size_from_name("[Freeship] nước giặt mẫu b 1000 ml")
    assert a == b == "1000ml"


def test_fold_is_the_one_folding_and_decompose_uses_it():
    assert net_size.fold("Đầu Lọc Nước") == "dau loc nuoc"
    assert decompose.fold is net_size.fold


def test_decompose_reads_sizes_through_the_kernel():
    """D600: one size parser. decompose's size helpers delegate; no unit table of its own."""
    tree = ast.parse(DECOMPOSE.read_text("utf-8"))
    assigned = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    for name in ("_NUMBER_UNIT", "_METRIC_UNITS", "_COUNT_UNITS"):
        assert name not in assigned, f"decompose.py still defines its own {name}"
    defined = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert "fold" not in defined
    assert "juli_backend.core.net_size" in DECOMPOSE.read_text("utf-8")


def test_decompose_size_facets_are_unchanged():
    """Pinned from decompose at the deploy tip 49f47ca2e, before the kernel switch."""
    titles = [
        decompose.Title("1", "Nước rửa chén Mẫu A 500ml hương chanh"),
        decompose.Title("2", "Nước rửa chén Mẫu A 500 ml"),
        decompose.Title("3", "Viên rửa chén 30 viên 1,5l"),
        decompose.Title("4", "Viên rửa chén 30 viên"),
    ]
    found = sorted((c.keyword, c.pattern, c.item_ids) for c in decompose.decompose(titles))
    assert found == [
        ("nước rửa chén", "type_function", ("1", "2")),
        ("nước rửa chén 500ml", "type_size", ("1", "2")),
        ("nước rửa chén mẫu", "common_phrase", ("1", "2")),
        ("rửa chén", "common_phrase", ("1", "2", "3", "4")),
        ("rửa chén 30 viên", "function_size", ("3", "4")),
        ("rửa chén 500ml", "function_size", ("1", "2")),
        ("rửa chén mẫu a", "common_phrase", ("1", "2")),
        ("viên rửa chén", "type_function", ("3", "4")),
        ("viên rửa chén 30 viên", "type_size", ("3", "4")),
    ]
    cleaned = decompose._clean("Nước giặt 1,5l 2 cuộn x3 size L 250 Gr")
    assert [t.word if t else None for t in cleaned] == [
        "nước",
        "giặt",
        "1,5l",
        "2 cuộn",
        None,
        None,
        "250g",
        None,
    ]


def test_the_kernel_imports_nothing_above_core():
    tree = ast.parse(KERNEL.read_text("utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("juli_backend.") or node.module.startswith(
                "juli_backend.core"
            ), node.module
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("juli_backend.") or alias.name.startswith(
                    "juli_backend.core"
                ), alias.name
