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
from collections import Counter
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
from tests.unit import test_sca_s1_sample
from tests.unit.test_sca_s1_sample import END, NOW

ROOT = Path(__file__).resolve().parents[2]
#: the C11 spy, as a fixture of this module (used through usefixtures below)
shopee_spy = test_sca_s1_sample.shopee_spy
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
    user, s = shop
    assert key not in rules.RULE_KEYS
    with pytest.raises(rules.RuleValidationError):
        rules.validate_rule(key, "", True)
    with pytest.raises(rules.RuleValidationError):
        await rules.set_rule(
            session, s.id, rule_key=key, scope_ref=None, value=True, set_by="team",
            set_by_user_id=None,
        )  # fmt: skip
    with pytest.raises(rules.RuleValidationError):
        await rules.delete_rule(session, s.id, rule_key=key, scope_ref=None)
    with pytest.raises(rules.RuleValidationError):
        await shop_inputs.write_rule(
            session, s.id, rule_key=key, scope_ref=None, value=True,
            actor=shop_inputs.Actor(set_by="team", user_id=user.id),
        )  # fmt: skip
    when = datetime(2026, 12, 30, 1, 0)
    with pytest.raises(rules.RuleValidationError):
        await rules.put_internal_rule(
            session, s.id, rule_key=key, value=True, set_by="team", set_by_user_id=None,
            set_at=when,
        )  # fmt: skip
    with pytest.raises(rules.RuleValidationError):
        await rules.claim_internal_rule(
            session, s.id, rule_key=key, scope_ref="", value=True, set_by="team",
            set_by_user_id=None, set_at=when,
        )  # fmt: skip
    with pytest.raises(rules.RuleValidationError):
        await rules.delete_internal_rule(session, s.id, rule_key=key)
    with pytest.raises(rules.RuleValidationError):
        await rules.release_internal_rule(session, s.id, rule_key=key, scope_ref="")
    actor = shop_inputs.Actor(set_by="team", user_id=user.id)
    with pytest.raises(rules.RuleValidationError):  # the import / bulk copier of rule values
        await shop_inputs.write_versions(
            session, s.id, [shop_inputs.RuleChange(key, "", True)], actor=actor, reason="import"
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
_DML = r"\b(insert\s+into|update|delete\s+from|copy|merge\s+into)\s+(only\s+)?"
SQL_WRITE_RE = re.compile(rf"{_DML}({_Q}\w+{_Q}\s*\.\s*)?{_Q}shop_rules{_Q}(?!\w)", re.I)
#: SQL whose target table is filled in at runtime (``format('DELETE FROM %I.%I')``, ``{}``)
DYN_SQL_RE = re.compile(rf"{_DML}(%I|%s|\{{)", re.I)
#: the head of an f-string / concatenation whose table comes next (``f"UPDATE {t}"``)
DML_TAIL_RE = re.compile(rf"{_DML}({_Q}\w+{_Q}\s*\.\s*)?$", re.I)
#: calls that write what their arguments name (Core, ORM session, Alembic, asyncpg)
WRITE_CALLS = {
    "insert", "update", "delete", "pg_insert", "sqlite_insert", "bulk_insert",
    "bulk_insert_mappings", "bulk_update_mappings", "bulk_save_objects", "add", "add_all",
    "merge", "copy_records_to_table", "copy_to_table", "executemany",
}  # fmt: skip
#: the write methods of a table object / of a ``Query``
TABLE_METHODS = {"insert", "update", "delete"}
SCAN_DIRS = ("backend/src", "scripts", "infra")
DATA_SUFFIXES = {".sql", ".sh", ".json", ".yaml", ".yml", ".csv", ".toml", ".txt", ".ini"}
SKIP_DIRS = {
    "node_modules", ".git", "tests", "__pycache__", ".next", ".turbo", ".worktrees", ".venv",
    "venv", ".venv-ci", ".mypy_cache", ".ruff_cache", ".pytest_cache",
}  # fmt: skip
MIGRATIONS = "backend/src/juli_backend/database/migrations"
RULES_PY = "backend/src/juli_backend/services/shop_rules/rules.py"
ACCEPTANCE = "scripts/shopee_reco_acceptance.py"
RESET_PY = "backend/src/juli_backend/services/sample_shop/reset.py"
MIGRATION_150 = f"{MIGRATIONS}/versions/150_b8_sample_shop_reload_fn.py"
MIGRATION_094 = f"{MIGRATIONS}/versions/094_user_privacy_and_consent.py"
#: every file that writes ``shop_rules`` today, pinned by CONTENT (each write form and how many
#: sites), with why it cannot set the switch. A new file, a new form or a new site fails until
#: it is reviewed here.
TABLE_WRITERS: dict[str, tuple[dict[str, int], str]] = {
    RULES_PY: (
        {"ORM row": 4, "add()": 2, "delete()": 1},
        "the one writer: every function refuses the key (RULE_KEYS / _internal_key) but "
        "set_bottleneck_engine, which refuses all but an Ops operator; the ORM guard backs it",
    ),
    ACCEPTANCE: (
        {"ORM row": 1, "add()": 1},
        "local acceptance script; ShopRule rows with literal seller keys only (pinned below); "
        "the ORM guard refuses the switch key at flush",
    ),
    RESET_PY: (
        {"runtime-named table": 1, "delete()": 2, "update()": 1},
        "sample-shop reset: DELETE by shop over tables named at runtime, and NULLs foreign keys "
        "of rows pointing at generated tables; never inserts, never sets a rule value (pinned "
        "below). A reload keeps shop_rules; the full wipe deletes it: the sample shop's switch "
        "row goes, i.e. it can only turn the sample shop OFF",
    ),
    MIGRATION_150: (
        {"dynamic SQL": 2},
        "the sample-shop reload function: EXECUTE format('DELETE FROM %I.%I') over its own "
        "table list, which does not hold shop_rules, and UPDATE ... SET <fk> = NULL on rows "
        "pointing at those tables (shop_rules points at none); pinned below",
    ),
    MIGRATION_094: (
        {"dynamic SQL": 5},
        "the privacy erasure function: DELETE a shop's rows from every shop table (shop_rules "
        "too: the shop is gone, its switch with it) and UPDATE ... SET <fk> = NULL "
        "(shop_rules.set_by_user_id of an erased user); never a rule key or value (pinned below)",
    ),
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


def _is_table_name(node: ast.AST, names: set[str]) -> bool:
    """``"shop_rules"`` (schema-qualified too) or a name bound to it."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.rsplit(".", 1)[-1].strip('"') == TABLE
    return isinstance(node, ast.Name) and node.id in names


class _Bindings:
    """Per file: the names bound to the ``ShopRule`` model, to its table name and to its table
    object (an import with or without ``as``, a module attribute, a plain assignment)."""

    def __init__(self, tree: ast.AST) -> None:
        self.models: set[str] = {"ShopRule"}
        self.names: set[str] = set()
        self.tables: set[str] = set()
        self.sa_tables: set[str] = set()  # ``table`` / ``Table`` imported from SQLAlchemy
        #: names bound only to string constants (``T = "x"``, ``for t in ("a", "b")``)
        self.strings: dict[str, set[str]] = {}
        unresolved: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == "ShopRule":
                        self.models.add(alias.asname or alias.name)
                    sqlalchemy = (node.module or "").startswith("sqlalchemy")
                    if alias.name in {"table", "Table"} and sqlalchemy:
                        self.sa_tables.add(alias.asname or alias.name)
        for loops in (False, False, False, True):  # assignments (to a fixpoint), then loops
            for node in ast.walk(tree):
                bound: list[tuple[ast.AST, ast.AST]] = []
                if not loops and isinstance(node, ast.Assign):
                    bound = [(t, node.value) for t in node.targets]
                elif not loops and isinstance(node, ast.AnnAssign) and node.value is not None:
                    bound = [(node.target, node.value)]
                elif loops and isinstance(node, ast.For | ast.AsyncFor | ast.comprehension):
                    bound = [(node.target, node.iter)]
                for target, value in bound:
                    if not isinstance(target, ast.Name):
                        continue
                    values = self._constants(value, iterate=loops)
                    if values is None:
                        unresolved.add(target.id)
                    else:
                        self.strings.setdefault(target.id, set()).update(values)
        for name in unresolved:  # bound to anything but constants somewhere: unknown
            self.strings.pop(name, None)
        assigns = [n for n in ast.walk(tree) if isinstance(n, ast.Assign | ast.AnnAssign)]
        changed = True
        while changed:  # X = ShopRule; Y = X; T = X.__tablename__; t = meta.tables[T] ...
            changed = False
            for node in assigns:
                value = node.value
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in (t for t in targets if isinstance(t, ast.Name)):
                    for kind, bucket in (
                        (self.is_model, self.models),
                        (self.is_name, self.names),
                        (self.is_table, self.tables),
                    ):
                        if value is not None and kind(value) and target.id not in bucket:
                            bucket.add(target.id)
                            changed = True

    def _constants(self, node: ast.AST, *, iterate: bool) -> set[str] | None:
        """The strings a binding can hold, or ``None`` when it is not only string constants."""
        if iterate:  # a loop target takes each element
            if isinstance(node, ast.Name):
                held = self.strings.get(node.id)
                return None if held is None else held
            if isinstance(node, ast.Tuple | ast.List | ast.Set):
                out: set[str] = set()
                for elt in node.elts:
                    one = self._constants(elt, iterate=False)
                    if one is None:
                        return None
                    out |= one
                return out
            return None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.Name):  # LINES inside (LINES, AFFILIATE)
            return self.strings.get(node.id)
        if isinstance(node, ast.Tuple | ast.List | ast.Set):  # TABLES = ("a", "b"): its elements
            return self._constants(node, iterate=True)
        if isinstance(node, ast.Call) and _named(node.func) == "frozenset" and node.args:
            return self._constants(node.args[0], iterate=True)
        return None

    def resolve(self, node: ast.AST) -> set[str] | None:
        """The strings an f-string part can be, or ``None`` when unknown."""
        if isinstance(node, ast.FormattedValue):
            node = node.value
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.Name):
            return self.strings.get(node.id)
        return None

    def is_sa_table_call(self, call: ast.Call) -> bool:
        func = call.func
        if isinstance(func, ast.Attribute):
            return func.attr in {"table", "Table"} and _named(func.value) in {"sa", "sqlalchemy"}
        return isinstance(func, ast.Name) and func.id in self.sa_tables

    def is_model(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.models
        return isinstance(node, ast.Attribute) and node.attr == "ShopRule"  # run_changes.ShopRule

    def is_name(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "__tablename__":
            return self.is_model(node.value)
        if isinstance(node, ast.Attribute) and node.attr == "name":  # ShopRule.__table__.name
            return self.is_table(node.value)
        return _is_table_name(node, self.names) and not isinstance(node, ast.Name)

    def is_table(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.tables
        if isinstance(node, ast.Attribute) and node.attr == "__table__":
            return self.is_model(node.value)
        if isinstance(node, ast.Subscript) and _named(node.value) == "tables":  # metadata.tables
            return _is_table_name(node.slice, self.names)
        if isinstance(node, ast.Call) and _named(node.func) in {"table", "Table"} and node.args:
            return _is_table_name(node.args[0], self.names)
        return False

    def names_the_table(self, node: ast.AST) -> bool:
        return any(self.is_model(n) or self.is_table(n) for n in ast.walk(node))


def _queries_the_model(call: ast.Call, b: _Bindings) -> bool:
    """``session.query(<model>)...<update|delete>(...)``: the model sits in the receiver chain."""
    node: ast.AST = call.func
    while isinstance(node, ast.Attribute | ast.Call):
        if isinstance(node, ast.Call):
            if _named(node.func) == "query" and any(b.names_the_table(a) for a in node.args):
                return True
            node = node.func
        else:
            node = node.value
    return False


def _python_writes(text: str) -> Counter[str]:
    """Every write site of the table in a Python file, by form (empty: it writes nothing)."""
    tree = ast.parse(text)
    docs = _docstrings(tree)
    b = _Bindings(tree)
    forms: Counter[str] = Counter()
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            if SQL_WRITE_RE.search(node.value):
                forms["raw SQL"] += 1
            elif DYN_SQL_RE.search(node.value):
                forms["dynamic SQL"] += len(DYN_SQL_RE.findall(node.value))
        target: ast.AST | None = None
        if isinstance(node, ast.JoinedStr) and len(node.values) > 1:  # f"UPDATE {table}"
            head = node.values[0]
            if isinstance(head, ast.Constant) and DML_TAIL_RE.search(str(head.value)):
                target = node.values[1]
        if isinstance(node, ast.BinOp) and isinstance(node.left, ast.Constant):  # "UPDATE " + t
            if DML_TAIL_RE.search(str(node.left.value)):
                target = node.right
        if target is not None:
            held = b.resolve(target)
            if held is None:
                forms["dynamic SQL"] += 1  # a table chosen at runtime: reviewed as a writer
            elif any(v.rsplit(".", 1)[-1].strip('"') == TABLE for v in held):
                forms["raw SQL"] += 1
    for call in calls:
        callee = _named(call.func)
        if b.is_model(call.func):
            forms["ORM row"] += 1
        elif callee in WRITE_CALLS and any(b.names_the_table(a) for a in call.args):
            forms[f"{callee}()"] += 1
        elif callee in TABLE_METHODS and isinstance(call.func, ast.Attribute):
            if b.is_table(call.func.value):  # ShopRule.__table__.insert()
                forms[f"{callee}()"] += 1
            elif _queries_the_model(call, b):  # Query.update / Query.delete
                forms[f"query.{callee}()"] += 1
    runtime = [
        c for c in calls if b.is_sa_table_call(c) and c.args and b.resolve(c.args[0]) is None
    ]
    writes = [  # sa.insert / sa.update / sa.delete (or the bare imported names) on any table
        c
        for c in calls
        if _named(c.func) in {"insert", "update", "delete"}
        and c.args
        and not b.names_the_table(c)
        and (isinstance(c.func, ast.Name) or _named(c.func.value) in {"sa", "sqlalchemy"})
    ]
    if runtime and writes:  # a SQLAlchemy table named by data, then written: reviewed as a writer
        forms["runtime-named table"] += len(runtime)
        for call in writes:
            forms[f"{_named(call.func)}()"] += 1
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


def _table_writers(root: Path) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for path in _files(root):
        rel = path.relative_to(root).as_posix()
        if path.suffix == ".py":
            forms = _python_writes(path.read_text(encoding="utf-8"))
        elif path.suffix in DATA_SUFFIXES:
            text = path.read_text(encoding="utf-8", errors="ignore")
            forms = Counter(
                {
                    "raw SQL": len(SQL_WRITE_RE.findall(text)),
                    "dynamic SQL": len(DYN_SQL_RE.findall(text)),
                }
            )
        else:
            continue
        forms = +Counter(forms)  # drop zero counts
        if forms:
            out[rel] = dict(forms)
    return out


def test_only_the_reviewed_files_write_the_shop_rules_table():
    """A new file, or a new write form or site in a reviewed one, fails here until it is
    reviewed: ``TABLE_WRITERS`` with its reason and a check that it refuses the switch key."""
    found = _table_writers(ROOT)
    assert found == {path: forms for path, (forms, _) in TABLE_WRITERS.items()}, found


def test_each_reviewed_writer_refuses_the_switch_key():
    """``rules.py``'s writers are tested above at runtime; the other four are pinned here."""
    from juli_backend.database import Base
    from juli_backend.services.sample_shop import reset
    from juli_backend.services.shop_rules.rules import RULE_KEYS

    # the acceptance script: its ShopRule rows take ``rule_key=key`` from one loop over literal
    # (key, scope, value) triples, every key a seller rule
    script = ast.parse((ROOT / ACCEPTANCE).read_text(encoding="utf-8"))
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

    # the sample-shop reset: a reload keeps shop_rules; its one UPDATE only NULLs foreign keys
    # of rows pointing at generated tables, and shop_rules points at none; it never inserts
    assert "public.shop_rules" in reset.SEED_TABLES
    assert "public.shop_rules" not in reset.GENERATED_TABLES
    parents = {f"public.{fk.column.table.name}" for fk in Base.metadata.tables[TABLE].foreign_keys}
    assert parents and not parents & reset.GENERATED_TABLES, parents
    tree = ast.parse((ROOT / RESET_PY).read_text(encoding="utf-8"))
    values = [  # the statement's .values(...) (not a dict's .values())
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and _named(n.func) == "values" and (n.args or n.keywords)
    ]
    assert len(values) == 1 and ast.unparse(values[0].args[0]) == "{c: None for c in fk.child_cols}"
    assert not {"insert", "pg_insert", "rule_key"} & {_named(n) for n in ast.walk(tree)}

    # migration 150: DELETE over a table list without shop_rules, and FK columns set to NULL
    text = (ROOT / MIGRATION_150).read_text(encoding="utf-8")
    assert TABLE not in text
    assert not re.search(r"\b(insert\s+into|copy|merge\s+into)\b", text, re.I)
    assert [m.group(1).lower() for m in DYN_SQL_RE.finditer(text)] == ["update", "delete from"]
    assert "format('%I = NULL', a.attname)" in text  # the UPDATE's SET list

    # migration 094: DELETE, and UPDATE ... SET <fk> = NULL; never an INSERT or a value
    text = (ROOT / MIGRATION_094).read_text(encoding="utf-8")
    verbs = [m.group(1).lower() for m in DYN_SQL_RE.finditer(text)]
    assert set(verbs) == {"delete from", "update"} and verbs.count("update") == 1, verbs
    assert "UPDATE %s SET %I = NULL WHERE %I = $1" in text
    assert not re.search(r"\b(insert\s+into|copy|merge\s+into)\b", text, re.I)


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


_ALIAS = "from juli_backend.models.run_changes import ShopRule as ShopRuleRow\n"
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
    # round 5: the table or model named indirectly
    "aliased insert": f"from sqlalchemy import insert\n{_ALIAS}\n\ndef plant(session, key):\n"
    "    return session.execute(insert(ShopRuleRow).values(rule_key=key))\n",
    "aliased __table__ insert": f"{_ALIAS}\n\ndef plant(session, key):\n"
    "    return session.execute(ShopRuleRow.__table__.insert().values(rule_key=key))\n",
    "aliased bulk_insert_mappings": f"{_ALIAS}\n\ndef plant(session, key):\n"
    "    session.bulk_insert_mappings(ShopRuleRow, [{'rule_key': key}])\n",
    "Query.update via an alias": f"{_ALIAS}\nRow = ShopRuleRow\n\n\ndef plant(session, key):\n"
    "    session.query(Row).filter(Row.rule_key == 'x').update({'rule_key': key})\n",
    "metadata.tables insert": "from sqlalchemy import insert\n"
    "from juli_backend.database import Base\n"
    "from juli_backend.models import run_changes\n\n"
    "NAME = run_changes.ShopRule.__tablename__\n\n\ndef plant(session, key):\n"
    "    rules = Base.metadata.tables[NAME]\n"
    "    return session.execute(insert(rules).values(rule_key=key))\n",
    "f-string SQL": "from sqlalchemy import text\n\n\ndef plant(session, table, key):\n"
    "    return session.execute(text(f'UPDATE {table} SET value = :k'), {'k': key})\n",
}


@pytest.mark.parametrize("form", sorted(PLANTS))
def test_the_table_scan_catches_a_planted_writer(tmp_path, form):
    """Each writer shape, planted under a scanned directory of a temp tree (never the repo)."""
    plant = tmp_path / MIGRATIONS / "versions" / "999_plant.py"
    plant.parent.mkdir(parents=True)
    plant.write_text(PLANTS[form], encoding="utf-8")
    assert set(_table_writers(tmp_path)) == {f"{MIGRATIONS}/versions/999_plant.py"}


def test_a_new_write_site_in_a_reviewed_file_fails_the_pin(tmp_path):
    """Pinned by content, not path: one more Core insert in a reviewed file changes its forms."""
    target = tmp_path / ACCEPTANCE
    target.parent.mkdir(parents=True)
    text = (ROOT / ACCEPTANCE).read_text(encoding="utf-8")
    target.write_text(text, encoding="utf-8")
    assert _table_writers(tmp_path) == {ACCEPTANCE: TABLE_WRITERS[ACCEPTANCE][0]}
    target.write_text(
        text + "\n\ndef plant(session, key):\n"
        "    return session.execute(insert(ShopRule).values(rule_key=key))\n",
        encoding="utf-8",
    )
    assert _table_writers(tmp_path) != {ACCEPTANCE: TABLE_WRITERS[ACCEPTANCE][0]}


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


def _flag_uses(tree: ast.Module) -> list[tuple[str, str]]:
    """Every use of ``_ENGINE_WRITER`` in the module as (enclosing function or "<module>", how)."""
    uses: list[tuple[str, str]] = []

    def visit(node: ast.AST, owner: str, parent: ast.AST | None) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            owner = node.name
        if isinstance(node, ast.Name) and node.id == "_ENGINE_WRITER":
            if isinstance(parent, ast.Attribute):
                how = parent.attr
            elif isinstance(node.ctx, ast.Store):
                how = "define"
            else:
                how = "bare"  # an alias, an argument: any escape
            uses.append((owner, how))
        for child in ast.iter_child_nodes(node):
            visit(child, owner, node)

    visit(tree, "<module>", None)
    return uses


def test_only_set_bottleneck_engine_sets_the_writer_flag():
    """Module level included: the flag is defined once, read by the guard, set and reset only by
    the writer; an alias, a module-level ``.set`` or a use in any other file fails."""
    tree = ast.parse((ROOT / RULES_PY).read_text(encoding="utf-8"))
    assert sorted(_flag_uses(tree)) == sorted(
        [
            ("<module>", "define"),
            ("_only_the_switch_writer", "get"),
            ("set_bottleneck_engine", "set"),
            ("set_bottleneck_engine", "reset"),
            ("set_bottleneck_engine", "set"),
            ("set_bottleneck_engine", "reset"),
        ]
    )
    planted = ast.parse(
        "_ENGINE_WRITER = ContextVar('x')\n_ENGINE_WRITER.set(True)\nw = _ENGINE_WRITER\n"
    )
    assert ("<module>", "set") in _flag_uses(planted) and ("<module>", "bare") in _flag_uses(
        planted
    )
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


def test_the_trigger_migration_and_the_writer_agree_on_the_flag_name():
    """D861: migration 174's guard reads the GUC the writer sets; one name, no drift. The
    writer's helper sets it with a bound parameter, and only ``set_bottleneck_engine`` calls it."""
    migration = (ROOT / MIGRATIONS / "versions/174_b5_engine_switch_trigger.py").read_text(
        encoding="utf-8"
    )
    assert f'FLAG = "{rules.BOTTLENECK_ENGINE_WRITER_GUC}"' in migration
    assert "current_setting('{FLAG}', true)" in migration
    tree = ast.parse((ROOT / RULES_PY).read_text(encoding="utf-8"))
    callers = sorted(
        fn.name
        for fn in ast.walk(tree)
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef)
        for call in ast.walk(fn)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "_set_engine_writer_guc"
    )
    assert callers and set(callers) == {"set_bottleneck_engine"}
