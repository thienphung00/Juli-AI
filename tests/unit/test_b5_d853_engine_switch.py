"""D853 (implementing D690 (B)): the per-shop switch of the bottleneck engine's screens and cards
is the shop rule ``bottleneck_engine`` (bool, default off), not ``decision_read_switches``.

- read: ``shop_rules.rules.bottleneck_engine_on`` (the one helper the signals reads and the card
  sync use); off for a shop with no row;
- one writer: ``rules.set_bottleneck_engine``, called only by the Ops route
  ``PUT /v1/ops/shops/{id}/bottleneck-engine`` (operator); the writer itself refuses anyone but an
  active Ops operator or admin (AuthZ at the service layer, not only the router). The key is not a
  ``RULE_KEYS`` key, so every seller-rule writer (``validate_rule`` / ``set_rule`` /
  ``delete_rule`` / ``shop_inputs.write_rule``, the seller's Quy tắc route, the Ops generic rule
  route, imports, restores, the sample shop) refuses it, and the internal-rule writers
  (``put_internal_rule``, ``claim_internal_rule``, ``delete_internal_rule``,
  ``release_internal_rule``: jobs, chain steps) refuse it too, even for a key built at runtime; an
  ORM guard refuses any other insert or update of the switch row (a row copier); a content scan of
  backend/src (migrations included) and scripts/ pins which files may hold the key in code or data
  and which files write ``shop_rules`` rows at all;
- two simultaneous first PUTs: the second answers ``changed: false``, not a 500;
- audit: every change writes one Ops audit row (actor, before -> after, time; never merged away),
  listed by ``GET /v1/ops/audit?shop_id=``;
- off at deploy for every shop, the sample shop included: nothing seeds it.
Synthetic shops only.
"""

from __future__ import annotations

import ast
import re
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.models.run_changes import ShopRule
from juli_backend.services import shop_inputs
from juli_backend.services.ops.staff import StaffMember
from juli_backend.services.shop_rules import rules
from tests.support.api import authenticate, build_app, client_for
from tests.support.builders import make_shop, make_user
from tests.unit.test_sca_s1_sample import END, NOW, shopee_spy  # noqa: F401 (the C11 spy)

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "backend/src/juli_backend"
KEY = "bottleneck_engine"
#: the key as a caller could build it at runtime (no literal for a scan to find)
RUNTIME_KEY = "".join(["bottleneck", "_", "engine"])
#: the only files that may name the switch's writer or its key
OPS_ROUTE = "api/routes/ops_shopee_analytics.py"
WRITER_FILES = {"services/shop_rules/rules.py", OPS_ROUTE}


def _staff(role: str, *, active: bool = True) -> StaffMember:
    return StaffMember(
        id=uuid.uuid4(), email=f"{role}@example.com", role=role, active=active, user_id=None
    )


OPERATOR = _staff("operator")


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
    on = await rules.set_bottleneck_engine(session, s.id, on=True, by=OPERATOR, user_id=None)
    assert on == (False, True)
    assert await rules.bottleneck_engine_on(session, s.id) is True
    off = await rules.set_bottleneck_engine(session, s.id, on=False, by=OPERATOR, user_id=None)
    assert off == (True, False)
    assert await rules.bottleneck_engine_on(session, s.id) is False
    # the switch is not a seller rule: the Quy tắc read model does not carry it
    assert not hasattr(await rules.get_rules(session, s.id), KEY)


async def test_the_writer_itself_refuses_anyone_but_an_ops_operator(session, shop):
    """F1: the service checks the acting principal, not only the router's ``Depends``."""
    seller, s = shop
    for who in (_staff("viewer"), _staff("operator", active=False), seller, None):
        with pytest.raises(rules.SwitchForbidden):
            await rules.set_bottleneck_engine(session, s.id, on=True, by=who, user_id=None)
    assert await rules.bottleneck_engine_on(session, s.id) is False
    on = await rules.set_bottleneck_engine(session, s.id, on=True, by=_staff("admin"), user_id=None)
    assert on == (False, True)


def test_the_setter_roles_are_the_ops_operator_roles():
    from juli_backend.models.ops import ROLE_ADMIN, ROLE_OPERATOR

    assert rules.ENGINE_SETTER_ROLES == {ROLE_OPERATOR, ROLE_ADMIN}


@pytest.mark.parametrize("key", [KEY, RUNTIME_KEY], ids=["literal", "runtime"])
async def test_every_generic_rule_writer_refuses_the_key(session, shop, key):
    KEY = key  # noqa: N806 (the same assertions for a literal and a runtime-built key)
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
    actor = shop_inputs.Actor(set_by="team", user_id=user.id)
    with pytest.raises(rules.RuleValidationError):  # the import / bulk copier of rule values
        await shop_inputs.write_versions(
            session, s.id, [shop_inputs.RuleChange(KEY, "", True)], actor=actor, reason="import"
        )
    assert await rules.bottleneck_engine_on(session, s.id) is False


async def test_a_row_copier_cannot_insert_or_update_the_switch(session, shop):
    """The runtime guard: an ORM insert or update of the switch row by anything but the writer
    (a shop clone copying every ``ShopRule``, a restore) is refused at flush."""
    shop_id = shop[1].id  # read before a rollback expires the shop row
    session.add(
        ShopRule(
            shop_id=shop_id, rule_key=RUNTIME_KEY, scope_ref="", value=True, set_by="team",
            set_by_user_id=None, set_at=datetime(2026, 12, 31, 1, 0),
        )
    )  # fmt: skip
    with pytest.raises(rules.RuleValidationError):
        await session.flush()
    await session.rollback()
    assert await rules.bottleneck_engine_on(session, shop_id) is False
    await rules.set_bottleneck_engine(session, shop_id, on=True, by=OPERATOR, user_id=None)
    await session.commit()
    row = await rules._engine_row(session, shop_id)
    assert row is not None
    row.value = False
    with pytest.raises(rules.RuleValidationError):
        await session.flush()
    await session.rollback()
    assert await rules.bottleneck_engine_on(session, shop_id) is True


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


def _stale_first_read(monkeypatch):
    """The race: the writer's first read misses the row another caller committed meanwhile."""
    real = rules._engine_row
    calls: list[int] = []

    async def stale(session, shop_id):
        calls.append(1)
        return None if len(calls) == 1 else await real(session, shop_id)

    monkeypatch.setattr(rules, "_engine_row", stale)


@pytest.mark.parametrize(("theirs", "want"), [(True, (True, True)), (False, (False, True))])
async def test_a_concurrent_first_write_rereads_instead_of_failing(
    session, shop, monkeypatch, theirs, want
):
    """F5: the insert hits the other caller's row (unique key): re-read it and go on."""
    _, s = shop
    await rules.set_bottleneck_engine(session, s.id, on=True, by=OPERATOR, user_id=None)
    if not theirs:
        await rules.set_bottleneck_engine(session, s.id, on=False, by=OPERATOR, user_id=None)
    await session.commit()
    _stale_first_read(monkeypatch)
    assert (
        await rules.set_bottleneck_engine(session, s.id, on=True, by=OPERATOR, user_id=None) == want
    )
    assert await rules.bottleneck_engine_on(session, s.id) is True


async def test_the_second_of_two_first_puts_is_no_500(session, shop, monkeypatch):
    from tests.unit.test_ops_shopee_dashboards import _ops_client

    _, s = shop
    await rules.set_bottleneck_engine(session, s.id, on=True, by=OPERATOR, user_id=None)
    await session.commit()  # the first caller's PUT
    app = await _ops_client(session, monkeypatch, "operator")
    _stale_first_read(monkeypatch)
    async with client_for(app) as client:
        second = await client.put(f"/v1/ops/shops/{s.id}/bottleneck-engine", json={"on": True})
        log = await client.get("/v1/ops/audit", params={"shop_id": str(s.id)})
    app.dependency_overrides.clear()
    assert second.status_code == 200, second.text
    assert second.json()["data"] == {"on": True, "changed": False}
    assert [r for r in log.json()["data"] if r["action"] == "bottleneck_engine_set"] == []


async def test_a_viewer_cannot_set_it(session, shop, monkeypatch):
    from tests.unit.test_ops_shopee_dashboards import _ops_client

    _, s = shop
    app = await _ops_client(session, monkeypatch, "viewer")
    async with client_for(app) as client:
        res = await client.put(f"/v1/ops/shops/{s.id}/bottleneck-engine", json={"on": True})
    app.dependency_overrides.clear()
    assert res.status_code == 403
    assert await rules.bottleneck_engine_on(session, s.id) is False


# -- who may name it: no job, backfill, chain step, migration, script or seller route ----------

#: the key as a word: not ``services.bottleneck_engine`` / ``bottleneck_engine/`` (the engine
#: package) nor ``bottleneck_engine_on`` / ``set_bottleneck_engine`` (longer names)
KEY_RE = re.compile(r"(?<![\w./])bottleneck_engine(?!\w)")
#: raw SQL that writes ``shop_rules`` rows
DML_RE = re.compile(r"\b(insert\s+into|update|delete\s+from)\s+shop_rules\b", re.IGNORECASE)
#: where code and data are scanned: backend/src (the Alembic migrations included) and scripts/
SCAN_ROOTS = ("backend/src", "scripts")
DATA_SUFFIXES = {".sql", ".sh", ".json", ".yaml", ".yml", ".csv", ".toml", ".txt", ".ini"}
MIGRATIONS = "backend/src/juli_backend/database/migrations"
RULES_PY = "backend/src/juli_backend/services/shop_rules/rules.py"
#: the only file whose CODE (not a docstring or comment) or data holds the key
KEY_FILES = {RULES_PY}
#: the only files that construct ``ShopRule`` rows or write ``shop_rules`` with SQL
ROW_WRITER_FILES = {RULES_PY, "scripts/shopee_reco_acceptance.py"}
#: the only files that name the writer or the key constant
NAME_FILES = {RULES_PY, "backend/src/juli_backend/api/routes/ops_shopee_analytics.py"}


def _docstrings(tree: ast.AST) -> set[int]:
    out: set[int] = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
            if isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                out.add(id(body[0].value))
    return out


def _named(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _scan_python(text: str) -> tuple[bool, bool, set[str]]:
    """(holds the key in code, writes shop_rules rows, the writer / constant names it uses)."""
    tree = ast.parse(text)
    docs = _docstrings(tree)
    strings = [
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs
    ]
    writes = any(DML_RE.search(v) for v in strings)
    names: set[str] = set()
    for node in ast.walk(tree):
        name = _named(node) or (node.asname or node.name if isinstance(node, ast.alias) else None)
        if name in {"set_bottleneck_engine", "BOTTLENECK_ENGINE"}:
            names.add(name.rsplit(".", 1)[-1])
        if isinstance(node, ast.Call):
            callee = _named(node.func)
            args = {_named(a) for a in node.args}
            if callee == "ShopRule" or (
                callee in {"insert", "update", "delete"} and "ShopRule" in args
            ):
                writes = True
    return any(KEY_RE.search(v) for v in strings), writes, names


def _scan(root: Path) -> tuple[set[str], set[str], set[str]]:
    """Every file under ``SCAN_ROOTS``: (files holding the key, files writing rows, files naming
    the writer or the constant), as paths relative to ``root``."""
    keys: set[str] = set()
    writers: set[str] = set()
    named: set[str] = set()
    for base in SCAN_ROOTS:
        for path in sorted((root / base).rglob("*")):
            if not path.is_file() or {"__pycache__", "node_modules"} & set(path.parts):
                continue
            rel = path.relative_to(root).as_posix()
            if path.suffix == ".py":
                key, writes, names = _scan_python(path.read_text(encoding="utf-8"))
            elif path.suffix in DATA_SUFFIXES:
                text = path.read_text(encoding="utf-8", errors="ignore")
                key, writes, names = bool(KEY_RE.search(text)), bool(DML_RE.search(text)), set()
            else:
                continue
            if key:
                keys.add(rel)
            if writes:
                writers.add(rel)
            if names:
                named.add(rel)
    return keys, writers, named


def test_only_the_rule_store_holds_the_key_and_writes_rule_rows():
    """By content, not by name: a migration, script, seed file, job or route that holds the key
    in code or data (inside a longer string or SQL too), or a new file that builds ``ShopRule``
    rows or writes ``shop_rules`` with SQL, fails here. Only the Ops route names the writer."""
    keys, writers, named = _scan(ROOT)
    assert keys == KEY_FILES, keys
    assert writers == ROW_WRITER_FILES, writers
    assert named == NAME_FILES, named


def test_the_scan_catches_planted_writers(tmp_path):
    """The scan's own red: writers planted in a temp tree (never in the repo) are all caught."""
    versions = tmp_path / MIGRATIONS / "versions"
    versions.mkdir(parents=True)
    (versions / "999_plant.py").write_text(
        '"""A plant."""\nfrom alembic import op\n\n\ndef upgrade():\n'
        '    op.execute("INSERT INTO shop_rules (shop_id, rule_key, value) '
        "SELECT id, 'bottleneck_engine', 'true' FROM shops\")\n",
        encoding="utf-8",
    )
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "clone_shop.py").write_text(
        "from juli_backend.models.run_changes import ShopRule\n\n\n"
        "def copy(session, rows):\n    for row in rows:\n        session.add(ShopRule(**row))\n",
        encoding="utf-8",
    )
    (scripts / "seed.sql").write_text(
        "update shop_rules set value = 'true' where rule_key = 'bottleneck_engine';\n",
        encoding="utf-8",
    )
    job = tmp_path / "backend/src/juli_backend/jobs"
    job.mkdir(parents=True)
    (job / "turn_on.py").write_text(
        "from juli_backend.services.shop_rules.rules import set_bottleneck_engine\n",
        encoding="utf-8",
    )
    keys, writers, named = _scan(tmp_path)
    plant = f"{MIGRATIONS}/versions/999_plant.py"
    assert keys == {plant, "scripts/seed.sql"}
    assert writers == {plant, "scripts/clone_shop.py", "scripts/seed.sql"}
    assert named == {"backend/src/juli_backend/jobs/turn_on.py"}


# -- off at deploy, the sample shop included -----------------------------------------------------


@pytest.mark.usefixtures("shopee_spy")
async def test_the_sample_shop_loads_with_the_switch_off(engine):
    from juli_backend.services.sample_shop import loader
    from juli_backend.services.sample_shop.generator import generate

    factory = async_sessionmaker(engine, expire_on_commit=False)
    report = await loader.load(factory, generate(END), now=NOW)
    async with factory() as session, with_shop_scope(session, report.shop_id):
        assert await rules.bottleneck_engine_on(session, report.shop_id) is False
