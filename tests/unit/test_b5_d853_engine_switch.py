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
import os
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


async def test_the_writer_refuses_a_viewer_or_a_deactivated_operator_behind_the_route(
    session, shop, monkeypatch
):
    """The route's 403 from the WRITER's own refusal: the router's ``Depends(operator)`` is
    replaced by a context that passes it (the seam), so only ``SwitchForbidden`` can refuse."""
    from juli_backend.api.routes.ops import OpsContext, operator
    from juli_backend.services.ops.staff import OpsUser
    from tests.unit.test_ops_shopee_dashboards import _ops_client

    shop_id = shop[1].id  # read before the route's rollback expires the shop row
    app = await _ops_client(session, monkeypatch, "operator")
    await session.commit()  # the staff row outlives the route's rollback

    def seam(staff: StaffMember):
        async def bypass() -> OpsContext:
            return OpsContext(staff=staff, user=OpsUser(id=uuid.uuid4(), email=staff.email))

        return bypass

    for staff in (_staff("viewer"), _staff("operator", active=False)):
        app.dependency_overrides[operator] = seam(staff)
        async with client_for(app) as client:
            res = await client.put(f"/v1/ops/shops/{shop_id}/bottleneck-engine", json={"on": True})
            log = await client.get("/v1/ops/audit", params={"shop_id": str(shop_id)})
        assert res.status_code == 403, res.text
        assert [r for r in log.json()["data"] if r["action"] == "bottleneck_engine_set"] == []
    app.dependency_overrides.clear()
    assert await rules.bottleneck_engine_on(session, shop_id) is False


# -- who writes the shop_rules TABLE at all (D853 round 4) ---------------------------------------
# Not by key and not by name: any file that writes the table, in any form, is a writer. The set
# is pinned with a reason each; a NEW writer fails here until it is reviewed and added (and shown
# to refuse the switch key). Scanned: backend/src (the Alembic migrations included), scripts/,
# infra/, and every SQL or JSON file of the repository outside tests/.

TABLE = "shop_rules"
#: raw SQL that writes the table: quoted or schema-qualified, ``INSERT`` / ``UPDATE`` /
#: ``DELETE`` / ``COPY`` / ``MERGE``
_Q = r"[\\\"`]*"  # optional quotes, escaped too (JSON)
SQL_WRITE_RE = re.compile(
    rf"\b(insert\s+into|update|delete\s+from|copy|merge\s+into)\s+(only\s+)?"
    rf"({_Q}\w+{_Q}\s*\.\s*)?{_Q}shop_rules{_Q}(?!\w)",
    re.IGNORECASE,
)
#: calls that write what their arguments name (Core, ORM session, Alembic, asyncpg)
WRITE_CALLS = {
    "insert", "update", "delete", "pg_insert", "sqlite_insert", "bulk_insert",
    "bulk_insert_mappings", "bulk_update_mappings", "bulk_save_objects", "add", "add_all",
    "merge", "copy_records_to_table", "copy_to_table", "executemany",
}  # fmt: skip
SCAN_DIRS = ("backend/src", "scripts", "infra")
DATA_SUFFIXES = {".sql", ".sh", ".json", ".yaml", ".yml", ".csv", ".toml", ".txt", ".ini"}
SKIP_DIRS = {
    "node_modules", ".git", "tests", "__pycache__", ".next", ".turbo", ".worktrees", ".venv",
    "venv", ".venv-ci", ".mypy_cache", ".ruff_cache", ".pytest_cache",
}  # fmt: skip
MIGRATIONS = "backend/src/juli_backend/database/migrations"
RULES_PY = "backend/src/juli_backend/services/shop_rules/rules.py"
#: every file that writes ``shop_rules`` today, and why it cannot set the switch
TABLE_WRITERS: dict[str, str] = {
    RULES_PY: "the one writer: every function refuses the key (RULE_KEYS / _internal_key) but "
    "set_bottleneck_engine, which refuses all but an Ops operator; the ORM guard backs it",
    "scripts/shopee_reco_acceptance.py": "local acceptance script; ShopRule rows with literal "
    "seller keys only (pinned below); the ORM guard refuses the switch key at flush",
}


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


def _is_table(node: ast.AST) -> bool:
    """``ShopRule``, ``ShopRule.__table__``, ``sa.table("shop_rules")`` / ``Table(...)``."""
    if isinstance(node, ast.Name) and node.id == "ShopRule":
        return True
    if isinstance(node, ast.Attribute) and node.attr == "__table__":
        return _named(node.value) == "ShopRule"
    return (
        isinstance(node, ast.Call)
        and _named(node.func) in {"table", "Table"}
        and bool(node.args)
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == TABLE
    )


def _python_writes(text: str) -> set[str]:
    """How a Python file writes the table (empty: it does not)."""
    tree = ast.parse(text)
    docs = _docstrings(tree)
    forms: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            if SQL_WRITE_RE.search(node.value):
                forms.add("raw SQL")
        if _is_table(node) and not isinstance(node, ast.Name):
            forms.add("a table object")
        if isinstance(node, ast.Call):
            callee = _named(node.func)
            if callee == "ShopRule":
                forms.add("ORM row")
            if callee in WRITE_CALLS and any(
                _is_table(n) for arg in node.args for n in ast.walk(arg)
            ):
                forms.add(f"{callee}()")
    return forms


def _files(root: Path):
    for base in SCAN_DIRS:
        top = root / base
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                yield Path(dirpath, name)
    for dirpath, dirnames, filenames in os.walk(root):  # SQL and JSON anywhere but tests/
        rel = Path(dirpath).relative_to(root).as_posix()
        dirnames[:] = [
            d for d in dirnames if d not in SKIP_DIRS and f"{rel}/{d}".lstrip("./") not in SCAN_DIRS
        ]
        for name in filenames:
            if name.endswith((".sql", ".json")):
                yield Path(dirpath, name)


def _table_writers(root: Path) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for path in _files(root):
        rel = path.relative_to(root).as_posix()
        if path.suffix == ".py":
            forms = _python_writes(path.read_text(encoding="utf-8"))
        elif path.suffix in DATA_SUFFIXES:
            text = path.read_text(encoding="utf-8", errors="ignore")
            forms = {"raw SQL"} if SQL_WRITE_RE.search(text) else set()
        else:
            continue
        if forms:
            out[rel] = forms
    return out


def test_only_the_reviewed_files_write_the_shop_rules_table():
    """A new file that writes ``shop_rules`` in any form fails here until it is reviewed: added
    to ``TABLE_WRITERS`` with its reason and a check that it refuses the switch key."""
    found = _table_writers(ROOT)
    assert set(found) == set(TABLE_WRITERS), {k: sorted(v) for k, v in found.items()}


def test_each_reviewed_writer_refuses_the_switch_key():
    """``rules.py``'s writers are tested above at runtime; the acceptance script is pinned here."""
    from juli_backend.services.shop_rules.rules import RULE_KEYS

    # the acceptance script: its ShopRule rows take ``rule_key=key`` from one loop over literal
    # (key, scope, value) triples, every key a seller rule
    script = ast.parse((ROOT / "scripts/shopee_reco_acceptance.py").read_text(encoding="utf-8"))
    rows = [n for n in ast.walk(script) if isinstance(n, ast.Call) and _named(n.func) == "ShopRule"]
    assert rows and all(
        isinstance(k.value, ast.Name) and k.value.id == "key"
        for r in rows
        for k in r.keywords
        if k.arg == "rule_key"
    )
    loops = [
        n
        for n in ast.walk(script)
        if isinstance(n, ast.For | ast.AsyncFor)
        and isinstance(n.target, ast.Tuple)
        and _named(n.target.elts[0]) == "key"
    ]
    assert len(loops) == 1 and isinstance(loops[0].iter, ast.Tuple)
    keys = {t.elts[0].value for t in loops[0].iter.elts if isinstance(t, ast.Tuple)}
    assert len(keys) == len(loops[0].iter.elts) and keys <= set(RULE_KEYS), keys


def test_only_the_ops_route_calls_the_switch_writer():
    named: set[str] = set()
    for base in SCAN_DIRS:
        for path in (ROOT / base).rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            names = {
                _named(n)
                or (
                    n.name
                    if isinstance(n, ast.alias | ast.FunctionDef | ast.AsyncFunctionDef)
                    else None
                )
                for n in ast.walk(tree)
            }
            if "set_bottleneck_engine" in names:
                named.add(path.relative_to(ROOT).as_posix())
    assert named == {RULES_PY, "backend/src/juli_backend/api/routes/ops_shopee_analytics.py"}


PLANTS: dict[str, str] = {
    "pg_insert": "from sqlalchemy.dialects.postgresql import insert as pg_insert\n"
    "from juli_backend.models.run_changes import ShopRule\n\n\n"
    "def plant(session, key):\n"
    "    return session.execute(pg_insert(ShopRule).values(rule_key=key))\n",
    "__table__": "from sqlalchemy import insert\n"
    "from juli_backend.models.run_changes import ShopRule\n"
    "\n\ndef plant(session, key):\n"
    "    return session.execute(insert(ShopRule.__table__).values(rule_key=key))\n",
    "sa.table": "import sqlalchemy as sa\n\n\ndef plant(session, key):\n"
    "    t = sa.table('shop_rules', sa.column('rule_key'))\n"
    "    return session.execute(sa.insert(t).values(rule_key=key))\n",
    "schema-qualified SQL": "from sqlalchemy import text\n\n\ndef plant(session, key):\n"
    '    return session.execute(text(\'INSERT INTO "public"."shop_rules" (rule_key) '
    "VALUES (:k)'), {'k': key})\n",
    "COPY": "def plant(cursor, data):\n"
    "    cursor.copy_expert('COPY public.shop_rules (rule_key) FROM STDIN', data)\n",
    "op.bulk_insert": "import sqlalchemy as sa\nfrom alembic import op\n\nKEY = 'x'\n\n\n"
    "def upgrade():\n    rules = sa.table('shop_rules', sa.column('rule_key'))\n"
    "    op.bulk_insert(rules, [{'rule_key': KEY}])\n",
}


@pytest.mark.parametrize("form", sorted(PLANTS))
def test_the_table_scan_catches_a_planted_writer(tmp_path, form):
    """Each writer shape, planted under a scanned directory of a temp tree (never the repo)."""
    plant = tmp_path / MIGRATIONS / "versions" / "999_plant.py"
    plant.parent.mkdir(parents=True)
    plant.write_text(PLANTS[form], encoding="utf-8")
    assert set(_table_writers(tmp_path)) == {f"{MIGRATIONS}/versions/999_plant.py"}


@pytest.mark.parametrize(
    ("where", "text"),
    [
        ("scripts/seed.sql", "update shop_rules set value = 'true';\n"),
        ("infra/scripts/fix.sh", "psql -c 'DELETE FROM public.shop_rules'\n"),
        ("contracts/fixtures/seed.json", '{"sql": "COPY \\"shop_rules\\" FROM STDIN"}\n'),
    ],
)
def test_the_table_scan_catches_planted_sql_and_json(tmp_path, where, text):
    target = tmp_path / where
    target.parent.mkdir(parents=True)
    target.write_text(text, encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/seed.sql").write_text(text, encoding="utf-8")  # tests/ is not scanned
    assert set(_table_writers(tmp_path)) == {where}


# -- the writer's bypass flag: only set_bottleneck_engine sets it, and it never leaks --------------


def test_only_set_bottleneck_engine_sets_the_writer_flag():
    tree = ast.parse((ROOT / RULES_PY).read_text(encoding="utf-8"))
    owners: dict[str, set[str]] = {}
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            for node in ast.walk(fn):
                if isinstance(node, ast.Attribute) and _named(node.value) == "_ENGINE_WRITER":
                    owners.setdefault(node.attr, set()).add(fn.name)
    assert owners == {
        "set": {"set_bottleneck_engine"},
        "reset": {"set_bottleneck_engine"},
        "get": {"_only_the_switch_writer"},
    }
    this = Path(__file__).resolve()
    for base in (*SCAN_DIRS, "tests"):
        for path in (ROOT / base).rglob("*.py"):
            if path.resolve() in (this, (ROOT / RULES_PY).resolve()):
                continue
            assert "_ENGINE_WRITER" not in path.read_text(encoding="utf-8"), path


async def test_a_pending_foreign_switch_row_does_not_ride_the_writers_flush(session, shop):
    """Anything else pending in the session flushes BEFORE the writer raises its flag, so a
    foreign switch row cannot pass the ORM guard inside the writer's own flush."""
    shop_id = shop[1].id
    session.add(
        ShopRule(
            shop_id=shop_id, rule_key=RUNTIME_KEY, scope_ref="other", value=True, set_by="team",
            set_by_user_id=None, set_at=datetime(2026, 12, 31, 1, 0),
        )
    )  # fmt: skip
    with session.no_autoflush, pytest.raises(rules.RuleValidationError):
        await rules.set_bottleneck_engine(session, shop_id, on=True, by=OPERATOR, user_id=None)
    await session.rollback()
    assert await rules.bottleneck_engine_on(session, shop_id) is False
    assert rules._ENGINE_WRITER.get() is False


async def test_the_writer_flag_is_reset_after_success_failure_and_in_other_tasks(
    session, shop, monkeypatch
):
    import asyncio

    _, s = shop
    seen: list[bool] = []

    async def other_task() -> None:
        await asyncio.sleep(0)
        seen.append(rules._ENGINE_WRITER.get())

    task = asyncio.create_task(other_task())
    await rules.set_bottleneck_engine(session, s.id, on=True, by=OPERATOR, user_id=None)
    await task
    assert rules._ENGINE_WRITER.get() is False and seen == [False]

    async def boom(*a, **kw):
        raise RuntimeError("flush failed")

    monkeypatch.setattr(session, "flush", boom)
    with pytest.raises(RuntimeError):
        await rules.set_bottleneck_engine(session, s.id, on=False, by=OPERATOR, user_id=None)
    assert rules._ENGINE_WRITER.get() is False


# -- off at deploy, the sample shop included -----------------------------------------------------


@pytest.mark.usefixtures("shopee_spy")
async def test_the_sample_shop_loads_with_the_switch_off(engine):
    from juli_backend.services.sample_shop import loader
    from juli_backend.services.sample_shop.generator import generate

    factory = async_sessionmaker(engine, expire_on_commit=False)
    report = await loader.load(factory, generate(END), now=NOW)
    async with factory() as session, with_shop_scope(session, report.shop_id):
        assert await rules.bottleneck_engine_on(session, report.shop_id) is False
