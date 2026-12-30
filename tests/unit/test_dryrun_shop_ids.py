"""GAP-eg3-listshops: the dry-run's shop enumeration reads ids and platform only.

`services/ops/overview.list_shops` returns every shop's owner email; the bounded read-only
dry run (`fasttrack/bin/dryrun_job.py`) needs only `(shop_id, platform)`. SQLite session.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

from juli_backend.models.platform_kernel import Shop, User

BIN = Path(__file__).resolve().parents[2] / "fasttrack" / "bin"


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, BIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, mod)
    spec.loader.exec_module(mod)
    return mod


scope = _load("ro_scope")
dryrun = _load("dryrun_job")


async def _seed(session: Any) -> dict[str, uuid.UUID]:
    user = User(id=uuid.uuid4(), phone="+84900000001", email="owner@example.invalid")
    tiktok = Shop(id=uuid.uuid4(), user_id=user.id, shop_name="s1", platform="tiktok")
    shopee = Shop(id=uuid.uuid4(), user_id=user.id, shop_name="s2", platform="shopee")
    session.add_all([user, tiktok, shopee])
    await session.flush()
    return {"tiktok": tiktok.id, "shopee": shopee.id}


def test_shop_ref_carries_only_shop_id_and_platform() -> None:
    assert {f.name for f in dataclasses.fields(scope.ShopRef)} == {"shop_id", "platform"}


@pytest.mark.asyncio
async def test_list_shop_refs_returns_ids_and_platform_only(session: Any) -> None:
    ids = await _seed(session)
    refs = await scope.list_shop_refs(session)
    assert {(r.shop_id, r.platform) for r in refs} == {
        (ids["tiktok"], "tiktok"),
        (ids["shopee"], "shopee"),
    }
    for ref in refs:
        assert {f.name for f in dataclasses.fields(ref)} == {"shop_id", "platform"}
        assert not hasattr(ref, "owner_email")


@pytest.mark.asyncio
async def test_listed_paths_never_call_list_shops(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await _seed(session)

    async def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("list_shops returns owner emails; the dry run must not call it")

    monkeypatch.setattr("juli_backend.services.ops.overview.list_shops", boom)
    assert await dryrun._shopee(session) == [ids["shopee"]]
    assert await dryrun._tiktok_listed(session) == [ids["tiktok"]]


def test_dryrun_source_does_not_reference_list_shops() -> None:
    source = (BIN / "dryrun_job.py").read_text()
    assert "list_shops(" not in source
    assert "import list_shops" not in source


def test_scope_restricts_sale_calendar_shops() -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    refs = [scope.ShopRef(a, "tiktok"), scope.ShopRef(b, "shopee")]
    token = dryrun.SCOPE.set(frozenset({a}))
    try:
        assert [r.shop_id for r in dryrun.scoped_shops(refs)] == [a]
    finally:
        dryrun.SCOPE.reset(token)
