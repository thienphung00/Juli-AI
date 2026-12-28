"""Kernel money rules (R1.K1-K4): every value pinned on a fixed table, before and after the move.

The tables were run green on the unchanged code first (old homes: ``shopee_profit.money`` and
the private copies), then the kernel had to give the same values (D453 behaviour freeze).
``rate_div`` (None when the divisor is <= 0) is NOT ``safe_div`` (None only when the divisor
== 0): a negative divisor tells them apart.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pytest

from eval.ratchet_base import base_tree, judge, pin_at_base, resolve_merge_base
from juli_backend.core import money as kernel
from juli_backend.services.shopee_profit import money as old_money

D = Decimal


@pytest.mark.parametrize(
    ("value", "expected"),
    [("1.5", "2"), ("2.5", "3"), ("-1.5", "-2"), ("0.49", "0"), ("1234.5", "1235")],
)
def test_core_money_values_unchanged_to_dong(value: str, expected: str) -> None:
    assert str(kernel.to_dong(D(value))) == expected


@pytest.mark.parametrize(
    ("value", "step", "expected"),
    [
        ("12999", "1000", "12000"),
        ("-1500", "1000", "-1000"),
        ("1000", "1000", "1000"),
        ("1499", "500", "1000"),
    ],
)
def test_core_money_values_unchanged_round_down_to(value: str, step: str, expected: str) -> None:
    assert kernel.round_down_to(D(value), D(step)) == D(expected)


def test_core_money_values_unchanged_round_down_to_refuses_a_zero_step() -> None:
    with pytest.raises(ValueError, match="step must be positive") as caught:
        kernel.round_down_to(D(5), D(0))
    assert caught.value.args == ("step must be positive",)


@pytest.mark.parametrize(
    ("rate", "places", "expected"),
    [
        (None, "0.1", None),
        ("0.12345", "0.1", "12.3"),
        ("0.12351", "0.1", "12.4"),
        ("-0.0005", "0.1", "-0.1"),
        ("0.123456", "0.01", "12.35"),
    ],
)
def test_core_money_values_unchanged_pct_points(
    rate: str | None, places: str, expected: str | None
) -> None:
    got = kernel.pct_points(None if rate is None else D(rate), places)
    assert (None if got is None else str(got)) == expected


def test_core_money_values_unchanged_constants() -> None:
    assert (kernel.ZERO, kernel.ONE, kernel.DISCOUNT_STEP) == (D(0), D(1), D(1000))


#: (numerator, denominator) -> safe_div result: None only for a divisor == 0.
SAFE_DIV = [(("1", "2"), "0.5"), (("1", "0"), None), (("1", "-2"), "-0.5"), (("0", "-1"), "0")]


@pytest.mark.parametrize(("args", "expected"), SAFE_DIV)
def test_safe_div_negative_denominator_unchanged(
    args: tuple[str, str], expected: str | None
) -> None:
    got = kernel.safe_div(D(args[0]), D(args[1]))
    assert got == (None if expected is None else D(expected))


#: (numerator, denominator) -> the old Decimal ``_div`` rule: None when a part is None or the
#: divisor is <= 0. A negative divisor is where it differs from ``safe_div``.
RATE_DIV = [
    (("1", "2"), "0.5"),
    (("1", "0"), None),
    (("1", "-2"), None),
    (("0", "-1"), None),
    (("-3", "4"), "-0.75"),
]
RATE_DIV_NONE = [((None, "2"), None), (("1", None), None), ((None, None), None)]


def _dec(value: str | None) -> Decimal | None:
    return None if value is None else D(value)


DivFn = Callable[[Decimal | None, Decimal | None], Decimal | None]


def _old_div_copies() -> list[DivFn]:
    """The kernel and the two names the former Decimal ``_div`` copies' modules call it by (F1
    removed the copies, R1.F1)."""
    from juli_backend.services.shopee_analytics import channel_split, metric_view

    return [
        kernel.rate_div,
        channel_split.rate_div,
        metric_view.rate_div,
    ]


@pytest.mark.parametrize(("args", "expected"), RATE_DIV)
def test_rate_div_negative_denominator_matches_old_div(
    args: tuple[str, str], expected: str | None
) -> None:
    for div in _old_div_copies():
        assert div(D(args[0]), D(args[1])) == _dec(expected), div


@pytest.mark.parametrize(("args", "expected"), RATE_DIV_NONE)
def test_rate_div_none_operand_matches_old_div(
    args: tuple[str | None, str | None], expected: None
) -> None:
    for div in _old_div_copies():
        assert div(_dec(args[0]), _dec(args[1])) is expected


def test_measure_spend_utilisation_uses_rate_div() -> None:
    from juli_backend.services.shopee_builder.engine_families import measure

    assert measure.rate_div is kernel.rate_div
    assert not hasattr(measure, "_div")


#: value -> str(Decimal) for the ``None if v is None else Decimal(str(v))`` rule.
OPT_DECIMAL = [
    (None, None),
    (0, "0"),
    (1.1, "1.1"),
    ("2.50", "2.50"),
    (D("3.00"), "3.00"),
    (-7, "-7"),
]
#: value -> str(Decimal) for the zero-default rule.
DEC_OR_ZERO = [(None, "0"), (5, "5"), (0.1, "0.1"), ("1.20", "1.20"), (D("-2.5"), "-2.5")]


CoerceFn = Callable[[Any], Decimal | None]


def _opt_call_sites() -> list[CoerceFn]:
    """The kernel plus the names the former copies' modules call it by (R1.K4)."""
    from juli_backend.services.shopee_analytics import loaders, rankings

    return [kernel.opt_decimal, loaders.opt_decimal, rankings.opt_decimal]


def _zero_call_sites() -> list[CoerceFn]:
    from juli_backend.services.shopee_analytics import loaders

    return [kernel.dec_or_zero, loaders.dec_or_zero]


@pytest.mark.parametrize(("value", "expected"), OPT_DECIMAL)
def test_opt_decimal_matches_old_copies(value: object, expected: str | None) -> None:
    for fn in _opt_call_sites():
        got = fn(value)
        assert (None if got is None else str(got)) == expected, fn


@pytest.mark.parametrize(("value", "expected"), DEC_OR_ZERO)
def test_dec_or_zero_matches_old_copies(value: object, expected: str) -> None:
    for fn in _zero_call_sites():
        assert str(fn(value)) == expected, fn


def test_opt_decimal_refuses_a_bool_like_old_copies() -> None:
    for fn in [*_opt_call_sites(), *_zero_call_sites()]:
        with pytest.raises(InvalidOperation) as caught:
            fn(True)
        assert caught.type is InvalidOperation


def test_former_coercion_copies_are_gone() -> None:
    from juli_backend.services import gold_kpi_envelope_serving
    from juli_backend.services.analytics_agent import metric_tools, registry_reads
    from juli_backend.services.lever_flows import measurement
    from juli_backend.services.shopee_analytics import loaders, rankings
    from juli_backend.services.shopee_builder.combo_options import models
    from juli_backend.services.shopee_profit import registry_ratios
    from juli_backend.services.shopee_recommendations import result_store

    gone = [
        (models, "_dec"),
        (registry_reads, "_dec"),
        (metric_tools, "_dec"),
        (result_store, "_d"),
        (registry_ratios, "_d"),
        (gold_kpi_envelope_serving, "_dec"),
        (measurement, "_dec"),
        (loaders, "_d"),  # F1 (R1.F1): the aliases are gone; the files call the kernel by name
        (loaders, "_z"),
        (rankings, "_dec"),
    ]
    assert [f"{m.__name__}.{name}" for m, name in gone if hasattr(m, name)] == []
    assert (loaders.opt_decimal, loaders.dec_or_zero, rankings.opt_decimal) == (
        kernel.opt_decimal,
        kernel.dec_or_zero,
        kernel.opt_decimal,
    )


# -- the old path is a shim; no new importer of it (D484 Q1) ----------------------------------

MONEY_NAMES = (
    "ZERO",
    "ONE",
    "DISCOUNT_STEP",
    "to_dong",
    "round_down_to",
    "pct_points",
    "safe_div",
    "rate_div",
    "opt_decimal",
    "dec_or_zero",
)


def test_money_shim_is_same_object() -> None:
    for name in MONEY_NAMES:
        assert getattr(old_money, name) is getattr(kernel, name), name


REPO = Path(__file__).resolve().parents[2]
SHIM_FILES = {
    "backend/src/juli_backend/services/shopee_profit/money.py",
    "backend/src/juli_backend/services/shopee_analytics/windows.py",
    "backend/src/juli_backend/services/ops/access.py",
    "backend/src/juli_backend/services/ops/__init__.py",  # re-export unchanged (R1.K7)
    # the shim same-object tests import the old paths on purpose
    "tests/unit/test_core_money.py",
    "tests/unit/test_core_windows.py",
    "tests/unit/test_core_ops_access.py",
}
WINDOW_NAMES = frozenset(
    {"Window", "InvalidWindow", "resolve_window", "MAX_WINDOW_DAYS", "PERIOD_KINDS", "PeriodKind"}
)


def _imports_old_path(node: ast.ImportFrom, path: str) -> bool:
    module, names = node.module or "", {alias.name for alias in node.names}
    if path == "money":
        old = "juli_backend.services.shopee_profit"
        return module == f"{old}.money" or (module == old and "money" in names)
    if path == "windows":  # the kernel names only; the anchor block stays there (F1)
        return module == "juli_backend.services.shopee_analytics.windows" and bool(
            names & WINDOW_NAMES
        )
    old = "juli_backend.services.ops"
    return module == f"{old}.access" or (module == old and "access" in names)


#: Text every importer of an old path contains; files without it are not parsed (speed).
_OLD_PATH_TEXT = {
    "money": "shopee_profit",
    "windows": "shopee_analytics.windows",
    "access": "services.ops",
}


def _importer_count(path: str, root: Path = REPO) -> int:
    count = 0
    for base in ("backend/src", "tests"):
        for file in (root / base).rglob("*.py"):
            rel = file.relative_to(root).as_posix()
            if rel in SHIM_FILES or rel.startswith("backend/src/juli_backend/core/"):
                continue
            source = file.read_text(encoding="utf-8")
            if _OLD_PATH_TEXT[path] not in source:
                continue
            count += sum(
                1
                for node in ast.walk(ast.parse(source))
                if isinstance(node, ast.ImportFrom) and _imports_old_path(node, path)
            )
    return count


#: Import lines of each old path when the shims landed (R1; base had 62 / 79 / 37). A
#: ceiling: lower it when a caller moves to ``juli_backend.core``; never raise it (new code
#: imports the kernel).
SHIM_IMPORTER_CEILING = {"money": 61, "windows": 78, "access": 37}


@pytest.mark.parametrize("path", sorted(SHIM_IMPORTER_CEILING))
def test_kernel_shim_importers_do_not_grow(path: str) -> None:
    sha = resolve_merge_base(REPO)
    tree = base_tree(REPO, sha) if sha else None
    base_ceilings = pin_at_base(REPO, sha, "tests/unit/test_core_money.py", "SHIM_IMPORTER_CEILING")
    verdict = judge(
        _importer_count(path),
        SHIM_IMPORTER_CEILING[path],
        None if tree is None else _importer_count(path, tree),
        what=f"{path} shim importers",
        lower_to="(SHIM_IMPORTER_CEILING in tests/unit/test_core_money.py)",
        base_pinned=base_ceilings.get(path) if isinstance(base_ceilings, dict) else None,
    )
    assert verdict.ok is True, verdict.message
    verdict.warn_hint()


#: The kernel modules R1 added. (``core.security`` predates R1 and imports ``integrations``;
#: the import-boundary baseline tracks that, not this test.)
KERNEL_MODULES = ("money.py", "windows.py", "ops_access.py")


def test_core_imports_no_upper_layer() -> None:
    upper = tuple(
        f"juli_backend.{pkg}" for pkg in ("services", "api", "workers", "ai", "integrations")
    )
    found = []
    for name in KERNEL_MODULES:
        file = REPO / "backend/src/juli_backend/core" / name
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            modules = (
                [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else []
            )
            found += [f"{file.name}: {m}" for m in modules if m.startswith(upper)]
    assert found == []


def test_no_private_zero_or_div_copy_left_in_shopee_analytics() -> None:
    """R1.F1: the eight private ``ZERO`` copies and the two Decimal ``_div`` copies are gone."""
    from juli_backend.services.shopee_analytics import (
        campaign_ad_days,
        channel_split,
        forecast_base,
        funnel,
        metric_view,
        product_ads,
        stored,
        tiktok_days,
    )

    for module in (
        stored,
        product_ads,
        channel_split,
        campaign_ad_days,
        tiktok_days,
        funnel,
        metric_view,
        forecast_base,
    ):
        assert module.ZERO is kernel.ZERO, module.__name__
    assert not hasattr(channel_split, "ZERO_D")
    assert not hasattr(channel_split, "_div") and not hasattr(metric_view, "_div")


# --- t5b: the keep-None copies folded into the kernel (old bodies kept here as the reference) --


def _old_dec_6dp(value: float | None) -> Decimal | None:
    """The body of the deleted ``measurement._dec`` / ``shopee_kpi.job._dec``."""
    return None if value is None else Decimal(repr(float(value))).quantize(Decimal("0.000001"))


def _old_num_float(value: Decimal | None) -> float | None:
    """The body of the deleted ``daily_funnel._num`` / ``computed_kpis._decimal_to_float``."""
    return None if value is None else float(value)


_SIX_DP_TABLE: list[Any] = [
    None,
    0,
    1,
    -3,
    0.1,
    2.5,
    -0.0000004,
    0.0000005,
    0.1234565,
    0.1234567,
    1e-9,
    123456789.123456789,
    D("0.1"),
    D("1.0000005"),
    "0.25",
    "3",
]


@pytest.mark.parametrize("value", _SIX_DP_TABLE)
def test_opt_decimal_6dp_equals_the_old_copies(value: Any) -> None:
    got, want = kernel.opt_decimal_6dp(value), _old_dec_6dp(value)
    assert got == want
    assert (got is None) == (want is None)
    if got is not None:
        assert got.as_tuple() == want.as_tuple()  # same exponent (6 places), not just equal


@pytest.mark.parametrize("value", ["abc", "", object()])
def test_opt_decimal_6dp_bad_input_raises_like_the_old_copies(value: Any) -> None:
    with pytest.raises((TypeError, ValueError)) as old:
        _old_dec_6dp(value)
    with pytest.raises((TypeError, ValueError)) as new:
        kernel.opt_decimal_6dp(value)
    assert new.type is old.type


@pytest.mark.parametrize(
    "value", [None, D("0"), D("1.5"), D("-2.25"), D("0.1"), D("1234567.891"), D("1E+3")]
)
def test_opt_float_equals_the_old_copies(value: Decimal | None) -> None:
    got, want = kernel.opt_float(value), _old_num_float(value)
    assert got == want
    assert type(got) is type(want)
