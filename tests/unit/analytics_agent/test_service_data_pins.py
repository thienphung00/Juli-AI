"""Pins of what Chat's `ServiceData` readers return on the bank's synthetic shop (t2-chat-gold).

Recorded from the readers BEFORE they moved from raw SQL to the typed gold reads
(`gold_reads`, D670) and the facts anchor (R1); every later commit must return the same values.
The worlds are the bank's three (Shopee, TikTok with the ads spend unknown, long history); every
figure is invented. Regenerate only on purpose: `JULI_PIN_WRITE=1 pytest <this file>`, and say
in the report why a value moved.
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.support.shopee_analytics import CUR_END, CUR_START, PREV_START
from tests.unit.analytics_agent.bank.sqlite_data import SqliteServiceData
from tests.unit.analytics_agent.bank.world import build_sqlite, sqlite_factory

PINS = Path(__file__).with_name("service_data_pins.json")
WORLDS = {"shopee": {}, "tiktok": {"tiktok": True}, "long": {"long": True}}
ITEMS = ("1001", "1002", "1003", "no-such-item")


def _plain(value: Any) -> Any:
    """One JSON form for a value whatever the driver typed it as (Decimal / int / float)."""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, int | float | Decimal):
        d = Decimal(str(value))
        return "0" if d == 0 else format(d.normalize(), "f")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, list | tuple):
        rows = [_plain(v) for v in value]
        return sorted(rows, key=lambda r: json.dumps(r, sort_keys=True))
    return str(value)


async def _readings(data: SqliteServiceData) -> dict[str, Any]:
    end, far = CUR_END, CUR_END + timedelta(days=30)
    out: dict[str, Any] = {
        "shop_daily": await data.shop_daily(end),
        "shop_daily_far": await data.shop_daily(far),
        "shop_daily_mid": await data.shop_daily(CUR_START),
        "product_daily": await data.product_daily(PREV_START, end),
        "source_daily": await data.source_daily(PREV_START, end),
        "ads_known_cur": await data.ads_known(CUR_START, end),
        "ads_known_far": await data.ads_known(CUR_START, far),
        "latest": await data.last_complete_day(end),
        "latest_mid": await data.last_complete_day(CUR_START),
        "latest_before_data": await data.last_complete_day(PREV_START - timedelta(days=400)),
    }
    for item in ITEMS:
        out[f"shop_daily_item_{item}"] = await data.shop_daily(end, item)
        out[f"source_daily_item_{item}"] = await data.source_daily(PREV_START, end, item)
    return out


@pytest.fixture(scope="module")
def worlds(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[Path, Any]]:
    """The bank's worlds, seeded once (seeding runs its own event loop, so not in the test)."""
    out = {}
    for name, kw in WORLDS.items():
        path = tmp_path_factory.mktemp(f"pins_{name}") / "shop.sqlite"
        out[name] = (path, build_sqlite(path, **kw))
    return out


@pytest.mark.parametrize("world", list(WORLDS))
async def test_service_data_readers_are_pinned(
    world: str, worlds: dict[str, tuple[Path, Any]]
) -> None:
    path, shop_id = worlds[world]
    platform = "tiktok" if world == "tiktok" else "shopee"
    async with sqlite_factory(path) as factory:
        got = _plain(await _readings(SqliteServiceData(factory, shop_id, platform=platform)))
    pins = json.loads(PINS.read_text(encoding="utf-8")) if PINS.exists() else {}
    if os.environ.get("JULI_PIN_WRITE") == "1":
        pins[world] = got
        PINS.write_text(json.dumps(pins, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    assert world in pins, "no pins recorded for this world"
    assert got["shop_daily"], "the world has shop rows: the pin inspects something"
    assert got == pins[world]
