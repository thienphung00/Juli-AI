"""A3: the chain's ready mark goes through the Ops audit service, not ``models.ops``."""

from __future__ import annotations

import pathlib
import tomllib
from datetime import timedelta

from juli_backend.repositories._base import utc_now_naive
from juli_backend.services.ops import audit
from tests.support.builders import make_tenant

ROOT = pathlib.Path(__file__).resolve().parents[3]
DAY_PY = ROOT / "backend/src/juli_backend/domains/stock_alert/services/day.py"


def test_the_stock_alert_contract_no_longer_excepts_models_ops():
    cfg = tomllib.loads((ROOT / ".importlinter.toml").read_text(encoding="utf-8"))
    contract = cfg["forbidden"]["stock_alert"]
    assert "juli_backend.models.ops" not in contract["outbound_baseline"]
    assert "juli_backend.models.ops" not in contract.get("allowed", [])


def test_day_service_does_not_import_the_ops_model():
    assert "models.ops" not in DAY_PY.read_text(encoding="utf-8")


async def test_entry_exists_matches_action_shop_and_window(session):
    _, shop = await make_tenant(session)
    _, other = await make_tenant(session)
    moment = utc_now_naive()
    await audit.record(session, audit.SYSTEM_ACTOR, "system_probe", shop_id=shop.id, at=moment)
    await session.flush()
    start = moment - timedelta(hours=1)
    end = moment + timedelta(hours=1)

    assert await audit.entry_exists(session, "system_probe", shop.id, start, end) is True
    assert await audit.entry_exists(session, "system_probe", other.id, start, end) is False
    assert await audit.entry_exists(session, "system_other", shop.id, start, end) is False
    later = end + timedelta(hours=1)
    assert await audit.entry_exists(session, "system_probe", shop.id, end, later) is False
