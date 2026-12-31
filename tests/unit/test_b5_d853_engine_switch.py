"""D853 (implementing D690 (B)): the per-shop switch of the bottleneck engine's screens and cards
is the shop rule ``bottleneck_engine`` (bool, default off), not ``decision_read_switches``.

- read: ``shop_rules.rules.bottleneck_engine_on`` (the one helper the signals reads and the card
  sync use); off for a shop with no row;
- one writer: ``rules.set_bottleneck_engine``, called only by the Ops route
  ``PUT /v1/ops/shops/{id}/bottleneck-engine`` (operator). The key is not a ``RULE_KEYS`` key, so
  every seller-rule writer (``validate_rule`` / ``set_rule`` / ``delete_rule`` /
  ``shop_inputs.write_rule``, the seller's Quy tắc route, the Ops generic rule route, imports,
  restores, the sample shop) refuses it, and the internal-rule writers (``put_internal_rule``,
  ``claim_internal_rule``, ``delete_internal_rule``, ``release_internal_rule``: jobs, chain steps)
  refuse it too; a scan of the tree pins who may name it;
- audit: every change writes one Ops audit row (actor, before -> after, time; never merged away),
  listed by ``GET /v1/ops/audit?shop_id=``;
- off at deploy for every shop, the sample shop included: nothing seeds it.
Synthetic shops only.
"""

from __future__ import annotations

import ast
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services import shop_inputs
from juli_backend.services.shop_rules import rules
from tests.support.api import authenticate, build_app, client_for
from tests.support.builders import make_shop, make_user
from tests.unit.test_sca_s1_sample import END, NOW, shopee_spy  # noqa: F401 (the C11 spy)

SRC = Path(__file__).resolve().parents[2] / "backend/src/juli_backend"
KEY = "bottleneck_engine"
#: the only files that may name the switch's writer or its key
OPS_ROUTE = "api/routes/ops_shopee_analytics.py"
WRITER_FILES = {"services/shop_rules/rules.py", OPS_ROUTE}


@pytest.fixture
async def shop(session):
    user = await make_user(session)
    shop = await make_shop(session, user, platform="shopee")
    await session.commit()
    return user, shop


# -- read and the one writer ---------------------------------------------------------------------


async def test_off_by_default_and_the_writer_turns_it_on_and_off(session, shop):
    _, s = shop
    assert await rules.bottleneck_engine_on(session, s.id) is False
    assert await rules.set_bottleneck_engine(session, s.id, on=True, user_id=None) == (False, True)
    assert await rules.bottleneck_engine_on(session, s.id) is True
    assert await rules.set_bottleneck_engine(session, s.id, on=False, user_id=None) == (True, False)
    assert await rules.bottleneck_engine_on(session, s.id) is False
    # the switch is not a seller rule: the Quy tắc read model does not carry it
    assert not hasattr(await rules.get_rules(session, s.id), KEY)


async def test_every_generic_rule_writer_refuses_the_key(session, shop):
    user, s = shop
    assert KEY not in rules.RULE_KEYS
    with pytest.raises(rules.RuleValidationError):
        rules.validate_rule(KEY, "", True)
    with pytest.raises(rules.RuleValidationError):
        await rules.set_rule(
            session, s.id, rule_key=KEY, scope_ref=None, value=True, set_by="team",
            set_by_user_id=None,
        )  # fmt: skip
    with pytest.raises(rules.RuleValidationError):
        await rules.delete_rule(session, s.id, rule_key=KEY, scope_ref=None)
    with pytest.raises(rules.RuleValidationError):
        await shop_inputs.write_rule(
            session, s.id, rule_key=KEY, scope_ref=None, value=True,
            actor=shop_inputs.Actor(set_by="team", user_id=user.id),
        )  # fmt: skip
    when = datetime(2026, 12, 30, 1, 0)
    with pytest.raises(rules.RuleValidationError):
        await rules.put_internal_rule(
            session, s.id, rule_key=KEY, value=True, set_by="team", set_by_user_id=None,
            set_at=when,
        )  # fmt: skip
    with pytest.raises(rules.RuleValidationError):
        await rules.claim_internal_rule(
            session, s.id, rule_key=KEY, scope_ref="", value=True, set_by="team",
            set_by_user_id=None, set_at=when,
        )  # fmt: skip
    with pytest.raises(rules.RuleValidationError):
        await rules.delete_internal_rule(session, s.id, rule_key=KEY)
    with pytest.raises(rules.RuleValidationError):
        await rules.release_internal_rule(session, s.id, rule_key=KEY, scope_ref="")
    assert await rules.bottleneck_engine_on(session, s.id) is False


async def test_the_seller_rules_route_refuses_the_key(session, shop):
    user, s = shop
    app = build_app(session)
    authenticate(app, user=user, shop=s)
    async with client_for(app) as client:
        put = await client.put(f"/v1/demo/rules/{KEY}", json={"value": True, "set_by": "seller"})
        delete = await client.delete(f"/v1/demo/rules/{KEY}")
    app.dependency_overrides.clear()
    assert put.status_code == 422 and delete.status_code == 422
    assert await rules.bottleneck_engine_on(session, s.id) is False


# -- the Ops route and its audit -----------------------------------------------------------------


async def test_only_the_ops_route_sets_it_and_every_change_is_audited(session, shop, monkeypatch):
    from tests.unit.test_ops_shopee_dashboards import _ops_client

    _, s = shop
    app = await _ops_client(session, monkeypatch, "operator")
    base = f"/v1/ops/shops/{s.id}"
    async with client_for(app) as client:
        generic = await client.put(f"{base}/rules/{KEY}", json={"value": True})
        first = await client.get(f"{base}/bottleneck-engine")
        on = await client.put(f"{base}/bottleneck-engine", json={"on": True})
        again = await client.put(f"{base}/bottleneck-engine", json={"on": True})
        off = await client.put(f"{base}/bottleneck-engine", json={"on": False})
        log = await client.get("/v1/ops/audit", params={"shop_id": str(s.id)})
    app.dependency_overrides.clear()
    assert generic.status_code == 422  # the generic Ops rule route refuses it too
    assert first.status_code == 200 and first.json()["data"]["on"] is False
    assert on.status_code == 200 and on.json()["data"] == {"on": True, "changed": True}
    assert again.json()["data"] == {"on": True, "changed": False}  # no change, no row
    assert off.json()["data"] == {"on": False, "changed": True}
    assert await rules.bottleneck_engine_on(session, s.id) is False
    rows = [r for r in log.json()["data"] if r["action"] == "bottleneck_engine_set"]
    # newest first; an on then off within minutes is two rows (never merged away)
    assert [(r["before"], r["after"]) for r in rows] == [
        ({"on": True}, {"on": False}),
        ({"on": False}, {"on": True}),
    ]
    assert all(r["actor_email"] and r["at"] for r in rows)


async def test_a_viewer_cannot_set_it(session, shop, monkeypatch):
    from tests.unit.test_ops_shopee_dashboards import _ops_client

    _, s = shop
    app = await _ops_client(session, monkeypatch, "viewer")
    async with client_for(app) as client:
        res = await client.put(f"/v1/ops/shops/{s.id}/bottleneck-engine", json={"on": True})
    app.dependency_overrides.clear()
    assert res.status_code == 403
    assert await rules.bottleneck_engine_on(session, s.id) is False


# -- who may name it: no job, backfill, chain step or seller route ----------------------------


def _names(tree: ast.AST) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            out.add(node.id)
        elif isinstance(node, ast.Attribute):
            out.add(node.attr)
        elif isinstance(node, ast.alias):
            out.add(node.asname or node.name.rsplit(".", 1)[-1])
        elif isinstance(node, ast.Constant) and node.value == KEY:
            out.add(f"'{KEY}'")
    return out


def test_only_the_ops_route_and_the_rule_store_name_the_writer_or_the_key():
    """Every backend file is scanned: the writer (``set_bottleneck_engine``), the key constant
    (``BOTTLENECK_ENGINE``) and the key literal appear only in the rule store and the Ops route,
    so no job, backfill, chain step, import, sample-shop load or seller route can set it."""
    hits: dict[str, set[str]] = {}
    for path in SRC.rglob("*.py"):
        found = _names(ast.parse(path.read_text(encoding="utf-8"))) & {
            "set_bottleneck_engine", "BOTTLENECK_ENGINE", f"'{KEY}'",
        }  # fmt: skip
        if found:
            hits[str(path.relative_to(SRC))] = found
    assert set(hits) == WRITER_FILES, hits
    assert hits[OPS_ROUTE] == {"set_bottleneck_engine"}


# -- off at deploy, the sample shop included -----------------------------------------------------


@pytest.mark.usefixtures("shopee_spy")
async def test_the_sample_shop_loads_with_the_switch_off(engine):
    from juli_backend.services.sample_shop import loader
    from juli_backend.services.sample_shop.generator import generate

    factory = async_sessionmaker(engine, expire_on_commit=False)
    report = await loader.load(factory, generate(END), now=NOW)
    async with factory() as session, with_shop_scope(session, report.shop_id):
        assert await rules.bottleneck_engine_on(session, report.shop_id) is False


def test_nothing_seeds_it_in_data_files():
    """No fixture, seed or sample data file carries the key (a loader could copy it in)."""
    root = SRC.parents[2]
    for base in ("backend/src", "infra", "scripts"):
        for path in (root / base).rglob("*"):
            if path.suffix in {".json", ".yaml", ".yml", ".csv", ".sql", ".toml"}:
                assert KEY not in path.read_text(encoding="utf-8", errors="ignore"), path
