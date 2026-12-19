"""R1.P1 (D461, D473 Q5): the pack TEXT parser lives in the kernel ``core/pack_text.py``;
``shopee_profit/pack.py`` re-exports the same objects. Synthetic names only."""

from __future__ import annotations

import pytest

from juli_backend.core import pack_text
from juli_backend.services.shopee_profit import pack as old_pack

#: (name, pack_count_from_name, pack_count_of_line_name): recorded on the code before the move.
NAMES: list[tuple[str | None, int | None, int | None]] = [
    (None, None, None),
    ("", None, None),
    ("Combo 3 hộp", 3, 3),
    ("combo 10 hộp size L", 10, 10),
    ("Combo 2 30cm x5m", 2, 2),
    ("Set 3 cái", 3, 3),
    ("SET3", 3, 3),
    ("combo3", 3, 3),
    ("Combo 100 viên", 100, 100),
    ("Combo 101 viên", None, None),
    ("Combo 0", None, None),
    ("Combo 1", 1, 1),
    ("Combo 1000", None, None),
    ("Combo  7 chai", 7, 7),
    ("xcombo 3", None, None),
    ("subset 3", None, None),
    # Q167 (owner 2026-12-17): "bộ N" reads like "set N" (the sample shop's bento names)
    ("Bộ 2 màu", 2, 2),
    ("Bộ 4 cái", 4, 4),
    ("Bộ 3 hộp", 3, 3),
    ("Hộp 1040ml", None, None),
    ("Hộp 640ml", None, None),
    ("Bộ 101 cái", None, None),
    ("combộ 3", None, None),
    ("30cm", None, None),
    ("Size M", None, None),
    ("x3", None, 3),
    ("X2", None, 2),
    ("Hộp X2", None, 2),
    ("Màu đỏ ×4", None, 4),
    ("bộ x 2", None, 2),
    ("Loại A - x12", None, 12),
    ("x100", None, 100),
    ("x101", None, None),
    ("x1", None, None),
    ("x0", None, None),
    ("x3.5", None, None),
    ("x3,5", None, None),
    ("x3m", None, None),
    ("Size Mx2", None, None),
    ("30x40", None, None),
    ("30 x 40cm", None, None),
    ("30 x 40 x3", None, None),
    ("Combo 3 x2", 3, 3),
    ("Set 2 hộp x5", 2, 2),
    ("Đỏ x2 / Xanh x3", None, 2),
    ("COMBO 5 CHAI", 5, 5),
    ("Cômbo 3", None, None),
    ("Combo 3 hộp", 3, 3),
    ("  combo 4  ", 4, 4),
    ("Phân loại: set 6", 6, 6),
    ("1 set 6 chiếc", 6, 6),
    ("x 3", None, 3),
    ("X1000", None, None),
]


def test_pack_text_table_same_counts() -> None:
    assert len(NAMES) >= 40
    for name, from_name, of_line in NAMES:
        assert pack_text.pack_count_from_name(name) == from_name, name
        assert pack_text.pack_count_of_line_name(name) == of_line, name


@pytest.mark.parametrize("name", ["pack_count_from_name", "pack_count_of_line_name"])
def test_pack_shim_same_object(name: str) -> None:
    assert getattr(old_pack, name) is getattr(pack_text, name)


def test_pack_limit_is_one_constant() -> None:
    from juli_backend.services.shopee_builder import unit_price

    assert old_pack.MAX_PACK_COUNT is pack_text.MAX_PACK_COUNT or (
        old_pack.MAX_PACK_COUNT == pack_text.MAX_PACK_COUNT == 100
    )
    assert unit_price.MAX_MULTIPLIER == pack_text.MAX_PACK_COUNT
    assert not hasattr(unit_price, "_MULTI")


def test_core_pack_text_imports_no_upper_layer() -> None:
    import inspect

    source = inspect.getsource(pack_text)
    assert "juli_backend.services" not in source
    assert "juli_backend.api" not in source
