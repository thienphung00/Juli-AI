"""The Chat regression bank (owner decision #109): every seller question that has passed must
keep passing. One test id per case of `cases.json`, run end to end on the seeded synthetic shop
(SQLite) with the parser / router fakes the case gives; figures checked against the tab's own
service. A known gap is `xfail(strict=True)` naming it, so the fix flips it and the bank forces
the marker off; a case waiting for tag 2 is `pending` (also strict). Nothing is skipped.

How to add a case: `README.md` beside this file."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from tests.unit.analytics_agent.bank import runner
from tests.unit.analytics_agent.bank.sqlite_data import SqliteServiceData
from tests.unit.analytics_agent.bank.world import build_sqlite, sqlite_factory

CASES = runner.load_cases()


def _param(case: dict[str, Any]) -> Any:
    status = case.get("status", "pass")
    marks = []
    if status == "xfail":
        marks.append(pytest.mark.xfail(strict=True, reason=f"gap: {case['reason']}"))
    elif status == "pending":
        marks.append(pytest.mark.xfail(strict=True, reason=f"pending: {case['reason']}"))
    return pytest.param(case, id=case["id"], marks=marks)


@pytest.fixture(scope="session")
def bank_shop(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    path = tmp_path_factory.mktemp("chat_bank") / "shop.sqlite"
    return path, build_sqlite(path)


@pytest.fixture(scope="session")
def bank_tiktok_shop(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    """The same world with the ads spend unknown: what a TikTok shop's cases run on."""
    path = tmp_path_factory.mktemp("chat_bank_tiktok") / "shop.sqlite"
    return path, build_sqlite(path, tiktok=True)


@pytest.fixture(scope="session")
def bank_long_shop(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    """The same world with months of history and per-product traffic (`"world": "long"`)."""
    path = tmp_path_factory.mktemp("chat_bank_long") / "shop.sqlite"
    return path, build_sqlite(path, long=True)


@pytest.mark.parametrize("case", [_param(c) for c in CASES])
async def test_bank_case(
    case: dict[str, Any],
    bank_shop: tuple[Path, Any],
    bank_tiktok_shop: tuple[Path, Any],
    bank_long_shop: tuple[Path, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner.ungate_if_asked(case, monkeypatch)
    platform = case.get("platform", "shopee")
    if platform == "tiktok":
        path, shop_id = bank_tiktok_shop
    elif case.get("world") == "long":
        path, shop_id = bank_long_shop
    else:
        path, shop_id = bank_shop
    async with sqlite_factory(path) as factory:
        clock = datetime.fromisoformat(case["now"]) if case.get("now") else None
        data = SqliteServiceData(
            factory, shop_id, platform=platform, now=None if clock is None else lambda: clock
        )
        out = await runner.ask(factory, data, shop_id, case)
        problems = await runner.check(out, case, factory, shop_id)
    assert not problems, f"{case['id']} ({case['question']!r}):\n  - " + "\n  - ".join(problems)
