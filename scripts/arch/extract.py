"""Extract the Juli architecture from the repo itself into one architecture.json.

Usage: python scripts/arch/extract.py [--root <repo>] [--config architecture.toml] [--out <json>]

Reads only tracked files (git ls-files): no network, no database. Writes structure, never data.
Every fact comes from code, by convention, so new files appear without editing this script:
  modules      architecture.toml [module.*] path globs (the only hand-kept input)
  routes       FastAPI decorators (AST), APIRouter prefixes, string constants
  tables       SQLAlchemy __tablename__ / __table_args__ schema (AST)
  services     backend/src/juli_backend/services/<pkg>: files, imports of other services and models
  workers      Celery task decorators and beat schedule entries
  migrations   Alembic revision chain -> head
  pages        Next.js app/ folders -> URL; TS import graph from each page -> API paths it uses
  connector    API paths used by apps/connector
  stack        pyproject.toml and package.json
The output is deterministic: sorted, no commit, branch or timestamp, so a re-run on unchanged code
gives no diff. Lines of code are left out on purpose, so only structural changes make it drift.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import re
import subprocess
import tomllib
from collections import Counter, defaultdict
from pathlib import Path

BE = "backend/src/juli_backend"
GENERATED_DIR = "docs/architecture/generated/"
DEFAULT_OUT = GENERATED_DIR + "architecture.json"
TARGET_SNAPSHOT = GENERATED_DIR + "target.snapshot.toml"


def glob_to_regex(glob: str) -> re.Pattern[str]:
    """One glob to a regex: ``**`` crosses ``/``, ``*`` does not, ``{a,b}`` alternates."""
    out: list[str] = []
    i, depth = 0, 0
    while i < len(glob):
        c = glob[i]
        if c == "*":
            if glob[i : i + 2] == "**":
                i += 2
                if glob[i : i + 1] == "/":
                    out.append("(?:.*/)?")
                    i += 1
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "{":
            depth += 1
            out.append("(?:")
        elif c == "}" and depth:
            depth -= 1
            out.append(")")
        elif c == "," and depth:
            out.append("|")
        else:
            out.append(re.escape(c))
        i += 1
    if depth:
        raise ValueError(f"unbalanced braces in glob {glob!r}")
    return re.compile("".join(out))


# ---------------------------------------------------------------- table access (ETL-V2)
SQL_IDENT = r'"?[A-Za-z_]\w*"?(?:\."?[A-Za-z_]\w*"?)?'
RAW_INSERT = re.compile(rf"\bINSERT\s+INTO\s+({SQL_IDENT})", re.I)
RAW_UPDATE = re.compile(rf"\bUPDATE\s+(?:ONLY\s+)?({SQL_IDENT})\s+(?:AS\s+\w+\s+)?SET\b", re.I)
RAW_DELETE = re.compile(rf"\bDELETE\s+FROM\s+(?:ONLY\s+)?({SQL_IDENT})", re.I)
RAW_READ = re.compile(rf"\b(?:FROM|JOIN)\s+({SQL_IDENT})", re.I)
RAW_SELECT = re.compile(r"\bSELECT\b", re.I)
RAW_UPSERT = re.compile(r"\bON\s+CONFLICT\b", re.I)
CORE_WRITE = {
    "insert": "insert",
    "pg_insert": "insert",
    "sqlite_insert": "insert",
    "update": "update",
    "delete": "delete",
}
ORM_WRITE = {"add": "add", "add_all": "add", "merge": "merge", "delete": "delete"}
BULK_WRITE = {
    "bulk_insert_mappings": "insert",
    "bulk_save_objects": "insert",
    "bulk_update_mappings": "update",
}
READ_METHODS = {"query", "get", "select_from", "join", "outerjoin"}
# A model class handed to a helper named like a write (``_upsert_silver(session, Model, ...)``):
# the file naming the model is the writer, the helper only receives the class.
HELPER_WRITE = (
    ("upsert", "upsert"),
    ("replace", "upsert"),
    ("insert", "insert"),
    ("delete", "delete"),
)
SA_PREFIXES = ("sa", "sqlalchemy", "pg", "postgresql", "sqlite")
DYNAMIC_DELETE = "delete_dynamic"
# Writer kinds (GAP-w5-one-writer-test-missing, D708): only ``real`` writers count toward the
# one-writer rule. ``reset`` is the sample-shop reset (delete_dynamic), ``sample_seed`` a
# sample-shop file that writes the sample shop's rows, ``build`` a file whose only site is a
# factory returning an unsaved row. Migrations, models and tests are never scanned.
WRITER_REAL = "real"
WRITER_BUILD = "build"
WRITER_SAMPLE_SEED = "sample_seed"
WRITER_RESET = "reset"
SAMPLE_SHOP_DIR = "/services/sample_shop/"


def writer_kind(file: str, ops: set[str]) -> str:
    """The kind of one file's writes to one table (see ``WRITER_REAL``)."""
    if ops <= {DYNAMIC_DELETE}:
        return WRITER_RESET
    if SAMPLE_SHOP_DIR in file:
        return WRITER_SAMPLE_SEED
    if ops <= {"build", DYNAMIC_DELETE}:
        return WRITER_BUILD
    return WRITER_REAL


# Code levels, lowest first (D459; design/architecture/target.md level table).
LEVELS = ("X", "L0", "L1", "L1b", "L2", "L3", "L4", "L5a", "L5b", "L6")
JOB_DEPTH = 6  # call hops followed from a beat task to the table sites it reaches


# ---------------------------------------------------------------- beat times (ETL-V4)
VN_OFFSET_MIN = 7 * 60  # Vietnam is UTC+7 all year (no daylight saving)
MANY_RUNS = 48  # above this, a job's runs are drawn as one band, not listed


def cron_field(spec: object, lo: int, hi: int) -> list[int] | None:
    """One crontab field (``5``, ``"*"``, ``"*/30"``, ``"6-59/10"``, ``"1,7,13"``) to its values."""
    if isinstance(spec, int):
        return [spec] if lo <= spec <= hi else None
    if not isinstance(spec, str):
        return None
    out: set[int] = set()
    for part in spec.split(","):
        rng, _, step = part.partition("/")
        if rng == "*":
            a, b = lo, hi
        elif "-" in rng:
            a, b = (int(x) for x in rng.split("-", 1))
        elif rng.isdigit():
            a = int(rng)
            b = hi if step else a
        else:
            return None
        out.update(range(a, b + 1, int(step) if step else 1))
    return sorted(v for v in out if lo <= v <= hi)


def cron_minutes(sched: ast.AST | None) -> list[int] | None:
    """UTC minutes of the day a ``crontab(...)`` beat runs; None when it is not a plain daily
    crontab (an interval, or a day-of-week/month limit)."""
    if not (isinstance(sched, ast.Call) and getattr(sched.func, "id", "") == "crontab"):
        return None
    kw: dict[str, object] = {"minute": "*", "hour": "*"}
    for k in sched.keywords:
        if not isinstance(k.value, ast.Constant):
            return None
        kw[k.arg or ""] = k.value.value
    if set(kw) - {"minute", "hour"} or sched.args:
        return None
    minutes, hours = cron_field(kw["minute"], 0, 59), cron_field(kw["hour"], 0, 23)
    if minutes is None or hours is None:
        return None
    return sorted(h * 60 + m for h in hours for m in minutes)


def hhmm(minute_of_day: int) -> str:
    return f"{minute_of_day // 60:02d}:{minute_of_day % 60:02d}"


def beat_times(sched: ast.AST | None) -> dict:
    """VN-time (UTC+7) view of one beat schedule: the first and last run of the VN day (from
    00:00 VN), the run count per day and, for up to ``MANY_RUNS`` runs, every run time."""
    utc = cron_minutes(sched)
    if utc is None:
        return dict(first_vn="", last_vn="", runs_per_day=None, vn_times=[])
    vn = sorted((m + VN_OFFSET_MIN) % 1440 for m in utc)
    return dict(
        first_vn=hhmm(vn[0]),
        last_vn=hhmm(vn[-1]),
        runs_per_day=len(vn),
        vn_times=[hhmm(m) for m in vn] if len(vn) <= MANY_RUNS else [],
    )


def _scope_nodes(scope: ast.AST):
    """Every node of one function (or module) body, not descending into nested defs."""
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        n = stack.pop()
        yield n
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(n))


def _scopes(tree: ast.AST):
    """(qualified name, scope node) for the module and every function; methods as Class.method."""
    yield "<module>", tree

    def walk(node: ast.AST, prefix: str):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                q = f"{prefix}{ch.name}"
                yield q, ch
                yield from walk(ch, q + ".")
            elif isinstance(ch, ast.ClassDef):
                yield from walk(ch, f"{prefix}{ch.name}.")
            else:
                yield from walk(ch, prefix)

    yield from walk(tree, "")


def _session_like(n: ast.AST) -> bool:
    """``session``, ``s``, ``db``, ``self._session``: a receiver that adds a row to the ORM."""
    name = n.id if isinstance(n, ast.Name) else getattr(n, "attr", "")
    return "session" in name.lower() or name in ("s", "db", "sess")


def _call_name(call: ast.Call) -> str | None:
    f = call.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in SA_PREFIXES:
        return f.attr
    return None


def table_access_of(
    tree: ast.AST,
    name_to_table: dict[str, str],
    unique_attr: dict[str, str],
    known_tables: dict[str, str],
) -> tuple[list[tuple[str, str, str]], list[tuple[str, str]], dict[str, set[str]], list[str]]:
    """Write sites (function, op, table), read sites (function, table), calls per function, and
    the functions holding a dynamic delete (``sa.delete(t)`` on a table that is not a model).

    A parameter annotated with a model (``def _move(proposal: ShopProposal)``) is a row: an
    attribute assignment to it is an ``update`` and ``session.delete(param)`` a ``delete``.

    ``name_to_table``: names this file can use for a model (imports and its own classes).
    ``unique_attr``: model class name -> table, only where the class name is unique in the tree.
    ``known_tables``: raw-SQL spelling (bare or schema.table, lower case) -> table.
    A row is also followed through a same-file helper whose return annotation names models
    (``-> M | None``, ``-> tuple[A, B]``, ``-> list[tuple[A, B]]``; tuples unpack by position)
    and through a ``for`` loop over a list of rows loaded in the function (w5-r5 t1).
    Static and best effort: a helper in another file is not followed.
    """
    writes: set[tuple[str, str, str]] = set()
    reads: set[tuple[str, str]] = set()
    calls_in: dict[str, set[str]] = {}
    dynamic_deletes: set[str] = set()

    def annotated_table(ann: ast.AST | None) -> str | None:
        """The model a parameter annotation names: ``M``, ``"M"``, ``M | None``, ``Optional[M]``."""
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            return name_to_table.get(ann.value.split("|")[0].strip())
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            return annotated_table(ann.left) or annotated_table(ann.right)
        if isinstance(ann, ast.Subscript) and getattr(ann.value, "id", "") == "Optional":
            return annotated_table(ann.slice)
        return ref(ann) if isinstance(ann, ast.Name) else None

    def ref(n: ast.AST | None) -> str | None:
        """A model class (or its ``__table__``, or a column of it) named by an expression."""
        if isinstance(n, ast.Name):
            return name_to_table.get(n.id)
        if isinstance(n, ast.Attribute):
            if n.attr == "__table__":
                return ref(n.value)
            if isinstance(n.value, ast.Name):
                if n.value.id in name_to_table:
                    return name_to_table[n.value.id]  # a column: Model.col
                return unique_attr.get(n.attr)  # module.Model
        return None

    def returned_rows(ann: ast.AST | None) -> tuple[str | None, ...] | None:
        """The rows a return annotation names: ``(t,)`` for one model (or a list of it), one
        entry per position for ``tuple[A, B]`` (or a list of such tuples)."""
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except SyntaxError:
                return None
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            return returned_rows(ann.left) or returned_rows(ann.right)
        if isinstance(ann, ast.Subscript):
            outer = getattr(ann.value, "id", None) or getattr(ann.value, "attr", "")
            if outer == "tuple" and isinstance(ann.slice, ast.Tuple):
                shape = tuple(annotated_table(e) for e in ann.slice.elts)
                return shape if any(shape) else None
            if outer in ("Optional", "list", "List", "Sequence", "Iterable", "Iterator"):
                return returned_rows(ann.slice)
            return None
        t = annotated_table(ann)
        return (t,) if t else None

    returns: dict[str, tuple[str | None, ...] | None] = {}
    for qual, scope in _scopes(tree):
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            short = qual.split(".")[-1]
            shape = returned_rows(scope.returns)
            # two helpers with one short name and different shapes: follow neither
            returns[short] = shape if returns.get(short, shape) == shape else None

    def tables_in(expr: ast.AST) -> set[str]:
        out: set[str] = set()
        for c in ast.walk(expr):
            if not isinstance(c, ast.Call):
                continue
            if _call_name(c) == "select":
                out |= {t for a in c.args if (t := ref(a))}
            elif isinstance(c.func, ast.Attribute) and c.func.attr in ("query", "get"):
                if c.args and (t := ref(c.args[0])):
                    out.add(t)
        return out

    for qual, scope in _scopes(tree):
        nodes = list(_scope_nodes(scope))
        docstrings = {
            id(s.value)
            for s in nodes
            if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)
        }
        calls_in[qual] = {
            c.func.id if isinstance(c.func, ast.Name) else c.func.attr
            for c in nodes
            if isinstance(c, ast.Call) and isinstance(c.func, (ast.Name, ast.Attribute))
        }
        # variables bound to a model row: built here (constructed) or loaded (select/get/query)
        built: dict[str, str] = {}
        loaded: dict[str, str] = {}
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = scope.args
            for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs]:
                if t := annotated_table(arg.annotation):
                    loaded[arg.arg] = t  # a row passed in by the caller (GAP-arch-writer-param)
        # names bound to a list of row tuples (or one tuple) by a typed helper: name -> shape
        shaped: dict[str, tuple[str | None, ...]] = {}

        def helper_shape(core: ast.AST) -> tuple[str | None, ...] | None:
            if isinstance(core, ast.Name):
                if core.id in shaped:
                    return shaped[core.id]
                return (loaded[core.id],) if core.id in loaded else None
            if isinstance(core, ast.Call):
                f = core.func
                if isinstance(f, ast.Name):
                    return returns.get(f.id)
                if isinstance(f, ast.Attribute) and getattr(f.value, "id", "") in ("self", "cls"):
                    return returns.get(f.attr)
            return None

        # two passes: the walk is not in source order, and a loop may precede its list's binding
        for _ in range(2):
            for n in nodes:
                targets: list[ast.AST] = []
                value: ast.AST | None = None
                if isinstance(n, ast.Assign):
                    targets, value = n.targets, n.value
                elif isinstance(n, ast.AnnAssign) and n.value is not None:
                    targets, value = [n.target], n.value
                elif isinstance(n, (ast.For, ast.AsyncFor)):
                    targets, value = [n.target], n.iter
                if value is None:
                    continue
                names = [t.id for t in targets if isinstance(t, ast.Name)]
                core = value.value if isinstance(value, ast.Await) else value
                if isinstance(core, ast.Call) and isinstance(core.func, ast.Name):
                    if t := name_to_table.get(core.func.id):
                        built.update(dict.fromkeys(names, t))
                        continue
                found = tables_in(value)
                if len(found) == 1:
                    loaded.update(dict.fromkeys(names, next(iter(found))))
                    continue
                shape = helper_shape(core)
                if not shape:
                    continue
                for tg in targets:
                    if isinstance(tg, ast.Name):
                        if len(shape) == 1 and shape[0]:
                            loaded[tg.id] = shape[0]
                        elif len(shape) > 1:
                            shaped[tg.id] = shape
                    elif isinstance(tg, ast.Tuple) and len(tg.elts) == len(shape):
                        for elt, t in zip(tg.elts, shape, strict=True):
                            if isinstance(elt, ast.Name) and t:
                                loaded[elt.id] = t
        rows = {**built, **loaded}
        # local names bound to model classes: ``t = Model`` and ``for model in (A, B):``
        aliases: dict[str, set[str]] = defaultdict(set)
        for n in nodes:
            if isinstance(n, ast.Assign) and (t := ref(n.value)):
                for tg in n.targets:
                    if isinstance(tg, ast.Name):
                        aliases[tg.id].add(t)
            elif isinstance(n, (ast.For, ast.AsyncFor)) and isinstance(n.target, ast.Name):
                if isinstance(n.iter, (ast.Tuple, ast.List)):
                    found = {t for e in n.iter.elts if (t := ref(e))}
                    if found and len(found) == len(n.iter.elts):
                        aliases[n.target.id] |= found

        def refs(n: ast.AST) -> set[str]:
            if isinstance(n, ast.Name) and n.id in aliases:
                return aliases[n.id]
            return {t} if (t := ref(n)) else set()

        def row_tables(arg: ast.AST, receiver: ast.AST) -> set[str]:
            """The rows ``session.add(arg)`` adds. A row named inside another model's
            constructor (``Card(proposal_id=p.id)``) or inside any other call is only read;
            a loaded row counts only when handed to a session (``seen.add(row)`` is a set),
            a row built here counts with any receiver (``repo.add(row)``)."""
            if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name):
                if t := name_to_table.get(arg.func.id):
                    return {t}
            out: set[str] = set()
            for c in ast.walk(arg):
                if isinstance(c, ast.Call) and isinstance(c.func, ast.Name):
                    if t := name_to_table.get(c.func.id):
                        out.add(t)
            if out:
                return out
            items = arg.elts if isinstance(arg, (ast.List, ast.Tuple, ast.Set)) else [arg]
            names = [i.id for i in items if isinstance(i, ast.Name)]
            session = _session_like(receiver)
            return {rows[i] for i in names if i in built or (session and i in rows)}

        upsert_here = False
        for n in nodes:
            if isinstance(n, ast.Call):
                nm = _call_name(n)
                callee = n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", "")
                if callee not in {*CORE_WRITE, *ORM_WRITE, *BULK_WRITE} and not callee.startswith(
                    "on_conflict"
                ):
                    for word, op in HELPER_WRITE:
                        if word in callee.lower():
                            for a in n.args:
                                if isinstance(a, (ast.Name, ast.Attribute)):
                                    writes |= {(qual, op, t) for t in refs(a)}
                            break
                if nm in CORE_WRITE and n.args and (ts := refs(n.args[0])):
                    writes |= {(qual, CORE_WRITE[nm], t) for t in ts}
                elif nm == "delete" and n.args and isinstance(n.args[0], ast.Name):
                    dynamic_deletes.add(qual)  # sa.delete(t): t built at run time
                elif nm == "select":
                    reads |= {(qual, t) for a in n.args for t in refs(a)}
                if isinstance(n.func, ast.Attribute):
                    attr = n.func.attr
                    val = n.func.value
                    if (
                        attr in ("insert", "update", "delete")
                        and isinstance(val, ast.Attribute)
                        and val.attr == "__table__"
                        and (t := ref(val))
                    ):
                        writes.add((qual, attr, t))  # Model.__table__.insert()
                    if attr in ORM_WRITE and n.args:
                        for t in row_tables(n.args[0], val):
                            writes.add((qual, ORM_WRITE[attr], t))
                    if attr in BULK_WRITE and n.args and (t := ref(n.args[0])):
                        writes.add((qual, BULK_WRITE[attr], t))
                    if attr in READ_METHODS and n.args and (t := ref(n.args[0])):
                        reads.add((qual, t))
                    if attr.startswith("on_conflict_do_"):
                        upsert_here = True
            elif isinstance(n, ast.Return) and isinstance(n.value, ast.Call):
                # ``return Model(...)``: a factory whose caller adds the row (still an insert site)
                if isinstance(n.value.func, ast.Name) and (t := name_to_table.get(n.value.func.id)):
                    writes.add((qual, "build", t))
            elif isinstance(n, (ast.Assign, ast.AugAssign)):
                tgs = n.targets if isinstance(n, ast.Assign) else [n.target]
                for tg in tgs:  # row.attr = value on a loaded (or passed-in) row: an ORM update
                    if (
                        isinstance(tg, ast.Attribute)
                        and isinstance(tg.value, ast.Name)
                        and tg.value.id in loaded
                    ):
                        writes.add((qual, "update", loaded[tg.value.id]))
        if upsert_here:  # on_conflict may sit in a later statement than the insert()
            for w in [w for w in writes if w[0] == qual and w[1] == "insert"]:
                writes.discard(w)
                writes.add((qual, "upsert", w[2]))
        # raw SQL inside string literals (docstrings excluded)
        for n in nodes:
            text = None
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings:
                text = n.value
            elif isinstance(n, ast.JoinedStr):
                text = " ".join(v.value for v in n.values if isinstance(v, ast.Constant)) or None
            if not text or len(text) < 12:
                continue
            upsert = bool(RAW_UPSERT.search(text))
            for m in RAW_INSERT.finditer(text):
                if t := known_tables.get(m.group(1).replace('"', "").lower()):
                    writes.add((qual, "upsert" if upsert else "insert", t))
            for m in RAW_UPDATE.finditer(text):
                if t := known_tables.get(m.group(1).replace('"', "").lower()):
                    writes.add((qual, "update", t))
            for m in RAW_DELETE.finditer(text):
                if t := known_tables.get(m.group(1).replace('"', "").lower()):
                    writes.add((qual, "delete", t))
            # FROM/JOIN count as a read only in a statement that SELECTs (prose says "from X" too)
            for m in (
                RAW_READ.finditer(RAW_DELETE.sub("DELETE ", text))
                if RAW_SELECT.search(text)
                else []
            ):
                if t := known_tables.get(m.group(1).replace('"', "").lower()):
                    reads.add((qual, t))
    return sorted(writes), sorted(reads), calls_in, sorted(dynamic_deletes)


# ---------------------------------------------------------------- target vs current (ETL-V5)
PLATFORMS = ("shopee", "tiktok", "both")  # the values a platform key may hold; else "shared"
PLATFORM_ORDER = ("shopee", "tiktok", "both", "shared")


def check_platform(value: object, where: str) -> str | None:
    """A ``platform`` key: one of shopee, tiktok, both (D552); anything else is refused."""
    if value is None:
        return None
    if value not in PLATFORMS:
        raise ValueError(f"{where}: platform must be one of {', '.join(PLATFORMS)}, got {value!r}")
    return str(value)


def vote(tags: list[str | None]) -> tuple[str, int, int, list[str]]:
    """Platform of a thing from the tags of its files: (platform, tagged, all, touched_by).

    One platform only when EVERY file carries it, ``both`` only when every file is tagged and both
    platforms appear. A thing with any untagged file is ``shared``; ``touched_by`` still names the
    platforms of its tagged files so the page can say "shared (touched by Shopee 1/6)".
    """
    touched: set[str] = set()
    for t in tags:
        if t:
            touched |= {"shopee", "tiktok"} if t == "both" else {t}
    tagged = sum(1 for t in tags if t)
    if not tags or tagged < len(tags):
        plat = "shared"
    else:
        plat = next(iter(touched)) if len(touched) == 1 else "both"
    return plat, tagged, len(tags), sorted(touched)


def target_platform(target: dict | None) -> dict[str, dict]:
    """Platform of each target module (the ``platform`` key of target.toml), else ``shared``."""
    out = {}
    for name, body in sorted((target or {}).get("module", {}).items()):
        plat = check_platform(body.get("platform"), f"target module {name}")
        out[name] = dict(
            platform=plat or "shared", level=body.get("level", ""), spec=body.get("spec", "")
        )
    return out


def platform_view(data: dict, target: dict | None) -> dict:
    """Names per kind and platform for the two-column page: current (from the extract) and target.

    A shared service or table that some tagged file touches shows
    ``name (touched by Shopee 1/6)``.
    """

    def names(kind: str, label) -> dict:
        out: dict[str, list[str]] = {p: [] for p in PLATFORM_ORDER}
        for row in data[kind]:
            out[row["platform"]].append(label(row))
        return {p: sorted(v) for p, v in out.items()}

    def partial(name: str, row: dict) -> str:
        pf = row["platform_files"]
        if row["platform"] != "shared" or not row["touched_by"]:
            return name
        who = " and ".join({"shopee": "Shopee", "tiktok": "TikTok"}[p] for p in row["touched_by"])
        return f"{name} (touched by {who} {pf['tagged']}/{pf['total']})"

    current = dict(
        modules=names("modules", lambda r: r["module"]),
        services=names("services", lambda r: partial(r["service"], r)),
        tables=names("tables", lambda r: partial(_tname(r), r)),
        tasks=names("tasks", lambda r: r["task"]),
        beat=names("beat", lambda r: r["entry"]),
        routes=names("routes", lambda r: f"{r['method']} {r['path']}"),
    )
    return dict(
        current=current,
        target=[dict(module=m, **v) for m, v in target_platform(target).items()],
    )


def _tname(t: dict) -> str:
    return (t["schema"] + "." if t["schema"] != "public" else "") + t["table"]


def writer_package(file: str) -> str:
    """The service/task package a write-site file belongs to (a repository module is its own)."""
    parts = file.removeprefix(BE + "/").split("/")
    if parts[0] == "domains":
        key = parts[:2]
    elif parts[0] in ("workers", "api") and len(parts) > 2:
        key = parts[:3]
    else:
        key = parts[:2]
    return "/".join(key).removesuffix(".py")


def target_diff(target: dict | None, modules: list, tables: list, table_access: dict) -> dict:
    """Compare the target (design/architecture/target.toml snapshot) with the current tree.

    Matching: a current module meets the target through ``[map]`` (v7 s6.2) only; a table by its
    exact name (schema-qualified when not public). A target writer ``w`` covers the target modules
    ``w`` and ``w/...``. Pure and deterministic: every list is sorted.
    """
    counts = dict(missing=0, extra=0, wrong_level=0, extra_writers=0, pending=0)
    empty = dict(
        present=False,
        unclassified_tables=0,
        counts=counts,
        missing=dict(modules=[], tables=[]),
        extra=dict(modules=[], tables=[], retired_still_exist=[]),
        wrong_level=[],
        extra_writers=[],
        pending=[],
    )
    if not target:
        return empty
    t_mods = target.get("module", {})
    t_map = target.get("map", {})
    t_tabs = target.get("table", {})
    retire = sorted(target.get("retire", {}))
    current = {m["module"]: m.get("level") for m in modules}
    names = {_tname(t) for t in tables}

    referenced = {x for m, ts in t_map.items() if m in current for x in ts}
    missing_modules = sorted(m for m in t_mods if m not in referenced)
    missing_tables = sorted(n for n in t_tabs if n not in names)

    retired = sorted(n for n in names if any(fnmatch.fnmatchcase(n, pat) for pat in retire))
    extra_modules = sorted(m for m in current if m not in t_map)
    extra_tables = sorted(n for n in names if n not in t_tabs and n not in retired)

    wrong_level = []
    for m in sorted(current):
        lvs = {x: t_mods[x]["level"] for x in t_map.get(m, []) if x in t_mods}
        if lvs and current[m] not in lvs.values():
            wrong_level.append(dict(module=m, level=current[m], target_levels=lvs))

    extra_writers = []
    for name in sorted(t_tabs):
        sites = table_access.get(name, {}).get("write_sites", [])
        writer = t_tabs[name]["writer"]
        pkgs: dict[tuple[str, str], set[str]] = defaultdict(set)  # (package, module) -> files
        for w in sites:
            if not w.get("module") or w.get("op") == DYNAMIC_DELETE:
                continue
            pkgs[(writer_package(w["file"]), w["module"])].add(w["file"])
        entries = [
            dict(package=pkg, module=mod, files=sorted(fs))
            for (pkg, mod), fs in sorted(pkgs.items())
        ]
        if len({e["package"] for e in entries}) > 1:
            signal = "packages"  # more than one writer package: the one-writer rule is broken
        else:
            # one package, but in a module the map does not send to the target writer
            entries = [
                e
                for e in entries
                if not any(
                    x == writer or x.startswith(writer + "/") for x in t_map.get(e["module"], [])
                )
            ]
            signal = "module-map"
        if entries:
            extra_writers.append(
                dict(table=name, target_writer=writer, signal=signal, packages=entries)
            )
    pending = [
        dict(name=n, spec=b.get("spec", "")) for n, b in sorted(target.get("pending", {}).items())
    ]
    counts = dict(
        missing=len(missing_modules) + len(missing_tables),
        extra=len(extra_modules) + len(extra_tables) + len(retired),
        wrong_level=len(wrong_level),
        extra_writers=len(extra_writers),
        pending=len(pending),
    )
    return dict(
        present=True,
        # the tables no target writer owns: inside counts["extra"], shown apart and collapsed (D548)
        unclassified_tables=len(extra_tables),
        counts=counts,
        missing=dict(modules=missing_modules, tables=missing_tables),
        extra=dict(modules=extra_modules, tables=extra_tables, retired_still_exist=retired),
        wrong_level=wrong_level,
        extra_writers=extra_writers,
        pending=pending,
    )


RBW_WAIVERS = "read_before_write_waiver"


def apply_rbw_waivers(pairs: list[dict], waivers: list[dict], jobs: set[str]) -> list[dict]:
    """Mark each read-before-write pair waived or not, and return the stale waivers.

    A waiver is keyed by (reader, writer, table), never by run time: times change, the reason a
    pair is harmless does not. It needs a ``reason`` and an ``evidence`` (the file:line that makes
    the pair harmless); both job names must be beat entries and the key must be unique, else
    ValueError. A waiver that matches no found pair is stale and returned (the gate fails on it).
    ``pairs`` is changed in place: ``waived`` on every row, ``reason`` and ``evidence`` on waived
    rows."""
    by_key: dict[tuple[str, str, str], dict] = {}
    for i, w in enumerate(waivers):
        where = f"architecture.toml [[{RBW_WAIVERS}]] #{i + 1}"
        for field in ("reader", "writer", "table", "reason", "evidence"):
            if not str(w.get(field, "")).strip():
                raise ValueError(f"{where}: missing {field}")
        for field in ("reader", "writer"):
            if w[field] not in jobs:
                raise ValueError(f"{where}: {field} {w[field]!r} is not a beat entry")
        key = (w["reader"], w["writer"], w["table"])
        if key in by_key:
            raise ValueError(f"{where}: duplicate of {key}")
        by_key[key] = w
    used: set[tuple[str, str, str]] = set()
    for p in pairs:
        key = (p["reader"], p["writer"], p["table"])
        w = by_key.get(key)
        p["waived"] = w is not None
        if w is not None:
            used.add(key)
            p["reason"], p["evidence"] = w["reason"], w["evidence"]
    return [
        dict(reader=k[0], writer=k[1], table=k[2], reason=w["reason"])
        for k, w in sorted(by_key.items())
        if k not in used
    ]


def read_before_write_problems(checks: dict) -> list[str]:
    """What the V4 gate fails on: an unwaived pair, a stale waiver. The one assertion shared by
    the real-tree test and the planted-pair tests."""
    out = [
        f"unwaived: {p['reader']} ({p['reader_vn']}) reads {p['table']} before "
        f"{p['writer']} ({p['writer_vn']}) writes it"
        for p in checks["read_before_write"]
        if not p["waived"]
    ]
    out += [
        f"stale waiver: {w['reader']} / {w['writer']} / {w['table']} matches no pair"
        for w in checks["stale_waivers"]
    ]
    return out


def extract(root: Path, config: Path | None = None) -> dict:
    ROOT = Path(root).resolve()
    # A merge in progress leaves conflict markers in the files and the same path at several
    # index stages. The output would then be built from half-merged sources and still look
    # valid (a file that fails to parse is silently skipped), so refuse to run.
    unmerged = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--unmerged"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    if unmerged.strip():
        paths = sorted({line.split("\t", 1)[1] for line in unmerged.splitlines() if "\t" in line})
        raise SystemExit(
            f"extract.py: {len(paths)} unmerged path(s) in the index ({', '.join(paths[:5])}"
            f"{', ...' if len(paths) > 5 else ''}). Finish or abort the merge, then run again."
        )
    CFG = tomllib.loads((config or ROOT / "architecture.toml").read_text(encoding="utf-8"))
    tracked_out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True, check=True
    ).stdout
    # The tracked list comes from git alone, never from what is on disk: a sparse worktree (files
    # tracked but absent) and a full CI checkout must give byte-identical output.
    TRACKED = sorted(t for t in tracked_out.split("\n") if t)

    def read(rel: str) -> str:
        try:
            return (ROOT / rel).read_text(errors="ignore")
        except IsADirectoryError:
            return ""
        except FileNotFoundError:
            # tracked but not checked out (sparse worktree): read the committed blob instead
            blob = subprocess.run(
                ["git", "-C", str(ROOT), "show", f":{rel}"], capture_output=True, check=False
            )
            return blob.stdout.decode(errors="ignore") if blob.returncode == 0 else ""

    # ------------------------------------------------------------ domains (split Phase 2)
    # A moved module lives in domains/<d>/{services,api,workers,models}; its old path is a
    # ``sys.modules`` shim. The inventory keeps the old view: domain files are read under their old
    # path, shims are skipped, and an import of a shim counts as an import of the module it aliases.
    SHIMS: dict[str, str] = {}  # old dotted module -> the domain module it aliases
    for rel in TRACKED:
        if rel.startswith(BE + "/") and rel.endswith(".py"):
            src = read(rel)
            if "sys.modules[__name__] = _moved" in src:
                m = re.search(r"^from ([\w.]+) import (\w+) as _moved$", src, re.M)
                if m:
                    SHIMS[rel[len("backend/src/") : -3].replace("/", ".")] = f"{m[1]}.{m[2]}"
    domain_path = re.compile(rf"{BE}/domains/(\w+)/(services|api|workers)/(.+)")
    old_dir = {"services": "services/{d}/", "api": "api/routes/", "workers": "workers/tasks/"}

    # A shim names the domain file it aliases, so that file is read under the shim's path (a
    # domain may rename the package: market_forecast serves services/forecast and
    # services/shop_keywords). Other domain files fall back to the ``<layer>/<domain>/`` guess,
    # accepted only where it names a shim or a package ``__init__`` (never a live route file).
    def as_file(dotted: str) -> str:
        return f"backend/src/{dotted.replace('.', '/')}.py"

    # ETL-MC-leaf: a file moved twice (layer path -> domains/ -> features/) has two shims naming it;
    # the layer path (api/routes, services, workers) is its view, so a domains/ shim never wins.
    BY_SHIM = {
        as_file(new): as_file(old)
        for old, new in sorted(SHIMS.items(), key=lambda kv: ".domains." not in kv[0])
    }
    TRACKED_SET = set(TRACKED)
    SHIM_FILES = {as_file(old) for old in SHIMS}

    def legacy(rel: str) -> str:
        if rel in BY_SHIM:
            return BY_SHIM[rel]
        m = domain_path.fullmatch(rel)
        if m:
            guess = f"{BE}/{old_dir[m[2]].format(d=m[1])}{m[3]}"
            if guess in SHIM_FILES or (guess in TRACKED_SET and guess.endswith("/__init__.py")):
                return guess
        return rel

    moved = {legacy(rel) for rel in TRACKED if legacy(rel) != rel}  # old paths a domain now serves
    VIEW = sorted(
        (legacy(rel), rel)
        for rel in TRACKED
        if rel not in moved and rel[len("backend/src/") : -3].replace("/", ".") not in SHIMS
    )

    # ------------------------------------------------------------ modules (architecture.toml)
    MODULES = {
        name: (
            [glob_to_regex(g) for g in body.get("paths", [])],
            [glob_to_regex(g) for g in body.get("exclude", [])],
        )
        for name, body in CFG.get("module", {}).items()
    }

    def owners_of(rel: str) -> list[str]:
        return [
            n
            for n, (inc, exc) in MODULES.items()
            if any(p.fullmatch(rel) for p in inc) and not any(p.fullmatch(rel) for p in exc)
        ]

    def module_of(rel: str) -> str | None:
        found = owners_of(rel)
        return found[0] if len(found) == 1 else None

    # ---------------------------------------------------- platform lens (D552)
    # A tag comes from a module's ``platform`` key or from a [platform_adapters] glob, nowhere else.
    MOD_PLATFORM = {
        n: check_platform(body.get("platform"), f"module {n}")
        for n, body in CFG.get("module", {}).items()
    }
    ADAPTERS = [
        (check_platform(plat, "platform_adapters"), glob_to_regex(g))
        for plat, globs in sorted(CFG.get("platform_adapters", {}).items())
        for g in globs
    ]

    def file_tag(rel: str) -> str | None:
        own = owners_of(rel)
        if len(own) == 1 and MOD_PLATFORM.get(own[0]):
            return MOD_PLATFORM[own[0]]
        return next((plat for plat, rx in ADAPTERS if rx.fullmatch(rel)), None)

    mod_files: Counter = Counter()
    file_modules: list[list[str | None]] = []  # [path, module or None] per counted file (ETL-V1)
    backend_unowned, backend_double = [], []
    for rel in TRACKED:
        owners = owners_of(rel)
        # tests and our own output are not counted (the output would make the count chase itself)
        if not rel.startswith(("tests/", GENERATED_DIR)):
            file_modules.append([rel, owners[0] if len(owners) == 1 else None])
            if len(owners) == 1:
                mod_files[owners[0]] += 1
        if rel.startswith(BE + "/"):
            if not owners:
                backend_unowned.append(rel)
            elif len(owners) > 1:
                backend_double.append([rel, owners])
    modules = [
        dict(
            module=n,
            repo=CFG["module"][n].get("repo", "unassigned"),
            layer=CFG["module"][n].get("layer", ""),
            description=CFG["module"][n].get("description", ""),
            files=mod_files.get(n, 0),
            platform=MOD_PLATFORM.get(n) or "shared",
            platform_source="key" if MOD_PLATFORM.get(n) else "none",
        )
        for n in sorted(MODULES)
    ]

    # ---------------------------------------------------------------- python helpers
    def module_of_import(name: str) -> str | None:
        """juli_backend.services.<pkg>... -> services.<pkg>; models.<file> -> models.<file>."""
        name = SHIMS.get(name, name)
        parts = name.split(".")
        if len(parts) >= 4 and parts[:2] == ["juli_backend", "domains"] and parts[3] == "services":
            return f"services.{parts[2]}"
        if len(parts) >= 3 and parts[0] == "juli_backend" and parts[1] in ("services", "models"):
            return f"{parts[1]}.{parts[2]}"
        return None

    def py_imports(tree: ast.AST) -> list[tuple[str, list[str]]]:
        out = []
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.module:
                out.append((n.module, [a.name for a in n.names]))
                if n.module in ("juli_backend.services", "juli_backend.models"):
                    for a in n.names:
                        out.append((f"{n.module}.{a.name}", []))
            elif isinstance(n, ast.Import):
                for a in n.names:
                    out.append((a.name, []))
        return out

    parsed: dict[str, ast.AST | None] = {}

    def parse(rel: str):
        # one parse per file: the tables, services, routes and table-access passes share it
        if rel not in parsed:
            try:
                parsed[rel] = ast.parse(read(rel))
            except SyntaxError:
                parsed[rel] = None
        return parsed[rel]

    # ---------------------------------------------------------------- tables
    tables, class_to_table = [], {}
    for rel in TRACKED:
        if not (rel.startswith(BE) and rel.endswith(".py")):
            continue
        src = read(rel)
        if "__tablename__" not in src:
            continue
        tree = parse(rel)
        if not tree:
            continue
        for n in ast.walk(tree):
            if not isinstance(n, ast.ClassDef):
                continue
            tname, schema = None, "public"
            for st in n.body:
                if isinstance(st, ast.Assign) and any(
                    getattr(t, "id", "") == "__tablename__" for t in st.targets
                ):
                    if isinstance(st.value, ast.Constant):
                        tname = st.value.value
                if isinstance(st, ast.Assign) and any(
                    getattr(t, "id", "") == "__table_args__" for t in st.targets
                ):
                    m = re.search(r"['\"]schema['\"]\s*:\s*['\"](\w+)", ast.unparse(st.value))
                    if m:
                        schema = m.group(1)
            if tname:
                mod = rel[len("backend/src/") : -3].replace("/", ".")
                class_to_table[(mod, n.name)] = f"{schema}.{tname}" if schema != "public" else tname
                tables.append(
                    dict(table=tname, schema=schema, model=n.name, file=rel, module=module_of(rel))
                )

    model_classes_by_module: dict[str, dict[str, str]] = defaultdict(dict)
    for (mod, cls), t in class_to_table.items():
        model_classes_by_module[mod][cls] = t
    for old, new in SHIMS.items():
        if new in model_classes_by_module:
            model_classes_by_module[old] = model_classes_by_module[new]

    def tables_from_imports(imports) -> set[str]:
        out = set()
        for mod, names in imports:
            if mod in model_classes_by_module:
                for nm in names:
                    if nm in model_classes_by_module[mod]:
                        out.add(model_classes_by_module[mod][nm])
            if (
                mod.startswith("juli_backend.models")
                and mod in model_classes_by_module
                and not names
            ):
                out.update(model_classes_by_module[mod].values())
        return out

    # ---------------------------------------------------------------- services
    svc_files: dict[str, list[str]] = defaultdict(list)
    for view, rel in VIEW:
        if view.startswith(f"{BE}/services/") and view.endswith(".py"):
            rest = view[len(f"{BE}/services/") :]
            pkg = rest.split("/")[0].removesuffix(".py")
            if pkg != "__init__":
                svc_files[pkg].append(rel)

    services, svc_edges = [], Counter()
    svc_tables: dict[str, set[str]] = {}
    for pkg, rels in sorted(svc_files.items()):
        tbls, deps = set(), Counter()
        for rel in rels:
            tree = parse(rel)
            if not tree:
                continue
            imps = py_imports(tree)
            tbls |= tables_from_imports(imps)
            for mod, _ in imps:
                m = module_of_import(mod)
                if m and m.startswith("services.") and m[9:] != pkg and m[9:] in svc_files:
                    deps[m[9:]] += 1
        for d, c in deps.items():
            svc_edges[(pkg, d)] += c
        svc_tables[pkg] = tbls
        plat, tagged, total, touched = vote([file_tag(r) for r in rels])
        services.append(
            dict(
                service=pkg,
                files=len(rels),
                platform=plat,
                platform_files=dict(tagged=tagged, total=total),
                touched_by=touched,
                module=module_of(rels[0]),
                tables=sorted(tbls),
                imports=dict(deps),
            )
        )

    # ------------------------------------------------- table access: writers and readers (ETL-V2)
    # One row per write/read site {file, function, op}. The writer unit is the FILE holding the
    # site, tagged with its architecture.toml module. A repository helper counts as the repository
    # file; ``via_callers`` lists (best effort) the files that import that repository and call the
    # helper, so the json shows who drives it without moving the write to them.
    class_count = Counter(cls for (_m, cls) in class_to_table)
    unique_attr = {cls: t for (_m, cls), t in class_to_table.items() if class_count[cls] == 1}
    known_tables: dict[str, str] = {}
    bare_names: dict[str, set[str]] = defaultdict(set)
    for q in class_to_table.values():
        known_tables[q.lower()] = q
        bare_names[q.split(".")[-1].lower()].add(q)
    for bare, qualified in bare_names.items():
        if bare not in known_tables and len(qualified) == 1:
            known_tables[bare] = next(iter(qualified))

    def named_tables(tree: ast.AST) -> list[str]:
        """Closest static form of a catalogue-driven delete (``sample_shop/reset.py``): the
        tables the file names in its module-level constants, minus a ``KEEP*`` constant (the
        tables it leaves in place). Recorded as ``delete_dynamic`` sites."""
        out: set[str] = set()
        for st in getattr(tree, "body", []):
            if not isinstance(st, (ast.Assign, ast.AnnAssign)) or st.value is None:
                continue
            tgs = st.targets if isinstance(st, ast.Assign) else [st.target]
            if any(isinstance(t, ast.Name) and t.id.startswith("KEEP") for t in tgs):
                continue
            for c in ast.walk(st.value):
                if isinstance(c, ast.Constant) and isinstance(c.value, str):
                    key = c.value.lower().removeprefix("public.")
                    if t := known_tables.get(key):
                        out.add(t)
        return sorted(out)

    access_files: dict[str, dict] = {}
    for view, rel in VIEW:
        if not (view.startswith(BE + "/") and view.endswith(".py")):
            continue
        if "/models/" in view or "/database/migrations/" in view:
            continue
        tree = parse(rel)
        if not tree:
            continue
        own_mod = rel[len("backend/src/") : -3].replace("/", ".")
        names = dict(model_classes_by_module.get(own_mod, {}))
        imports: list[tuple[int, str, list[str]]] = []
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom):
                mod = SHIMS.get(n.module or "", n.module or "")
                imports.append((n.level, mod, [a.name for a in n.names]))
                for a in n.names:
                    t = model_classes_by_module.get(mod, {}).get(a.name) or unique_attr.get(a.name)
                    if t:
                        names[a.asname or a.name] = t
        w, r, calls_in, dyn = table_access_of(tree, names, unique_attr, known_tables)
        access_files[rel] = dict(
            writes=w,
            reads=r,
            dynamic=[(fn, t) for fn in dyn for t in named_tables(tree)] if dyn else [],
            calls_in=calls_in,
            imports=imports,
            classes=sorted(n.name for n in tree.body if isinstance(n, ast.ClassDef)),
        )

    def drives(caller: dict, repo_rel: str) -> bool:
        stem = Path(repo_rel).stem
        repo_classes = set(access_files[repo_rel]["classes"])
        for level, mod, names_ in caller["imports"]:
            tail = mod.split(".")[-1]
            if mod.endswith(f"repositories.{stem}") or (level and tail == stem):
                return True
            if tail == "repositories" and (stem in names_ or repo_classes & set(names_)):
                return True
        return False

    def via_callers(repo_rel: str, function: str) -> list[str]:
        info = access_files[repo_rel]
        reach = {function.split(".")[-1]}
        grew = True
        while grew:  # helpers called by other functions of the same repository file
            grew = False
            for qual, called in info["calls_in"].items():
                short = qual.split(".")[-1]
                if short not in reach and called & reach:
                    reach.add(short)
                    grew = True
        reach -= {"<module>", "__init__"}
        return sorted(
            rel
            for rel, other in access_files.items()
            if rel != repo_rel
            and not rel.startswith(f"{BE}/repositories/")
            and any(c & reach for c in other["calls_in"].values())
            and drives(other, repo_rel)
        )

    table_access: dict[str, dict] = {
        t: dict(write_sites=[], read_sites=[]) for t in sorted(set(class_to_table.values()))
    }
    for rel in sorted(access_files):
        info = access_files[rel]
        in_repo = rel.startswith(f"{BE}/repositories/")
        for fn, op, t in info["writes"]:
            table_access[t]["write_sites"].append(
                dict(
                    file=rel,
                    function=fn,
                    op=op,
                    module=module_of(rel),
                    via_callers=via_callers(rel, fn) if in_repo else [],
                )
            )
        for fn, t in info["dynamic"]:
            table_access[t]["write_sites"].append(
                dict(
                    file=rel, function=fn, op=DYNAMIC_DELETE, module=module_of(rel), via_callers=[]
                )
            )
        for fn, t in info["reads"]:
            table_access[t]["read_sites"].append(dict(file=rel, function=fn, module=module_of(rel)))
    for body in table_access.values():
        body["write_sites"].sort(key=lambda w: (w["file"], w["function"], w["op"]))
        # a reset (dynamic delete) is recorded but is not a content writer of the table
        body["writer_files"] = sorted(
            {s["file"] for s in body["write_sites"] if s["op"] != DYNAMIC_DELETE}
        )
        ops_of: dict[str, set[str]] = defaultdict(set)
        for site in body["write_sites"]:
            ops_of[site["file"]].add(site["op"])
        body["writer_kinds"] = {f: writer_kind(f, ops) for f, ops in sorted(ops_of.items())}
        body["reader_files"] = sorted({s["file"] for s in body["read_sites"]})

    # ------------------------------------------------- levels and upward imports (ETL-V3)
    # Each module has one level (architecture.toml ``level``; ``level_paths`` overrides it for
    # the files a glob matches). An import is upward when the imported file sits at a higher
    # level than the importing file: reported as the R2 baseline, never failed.
    level_paths = {
        name: [(glob_to_regex(g), lv) for g, lv in body.get("level_paths", {}).items()]
        for name, body in CFG.get("module", {}).items()
    }
    modules_without_level = sorted(
        n
        for n, body in CFG.get("module", {}).items()
        if body.get("level") not in LEVELS
        or any(lv not in LEVELS for lv in body.get("level_paths", {}).values())
    )

    def level_of(rel: str) -> str | None:
        mod = module_of(rel)
        if not mod:
            return None
        for rx, lv in level_paths.get(mod, []):
            if rx.fullmatch(rel):
                return lv
        return CFG["module"][mod].get("level")

    for m in modules:
        m["level"] = CFG["module"][m["module"]].get("level")

    def resolve_dotted(dotted: str) -> str | None:
        """A dotted module to its tracked file; a shim resolves to the module it aliases."""
        dotted = SHIMS.get(dotted, dotted)
        for cand in (as_file(dotted), as_file(dotted + ".__init__")):
            if cand in TRACKED_SET and cand not in SHIM_FILES:
                return cand
        return None

    def import_targets(rel: str, tree: ast.AST) -> dict[str, tuple[str, str | None]]:
        """Local name -> (file, imported symbol or None for a module), juli_backend only."""
        here = rel[len("backend/src/") : -3].split("/")
        out: dict[str, tuple[str, str | None]] = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom):
                if n.level:
                    base = here[: len(here) - n.level]
                    mod = ".".join([*base, *(n.module.split(".") if n.module else [])])
                else:
                    mod = n.module or ""
                if not mod.startswith("juli_backend"):
                    continue
                for a in n.names:
                    sub = resolve_dotted(f"{mod}.{a.name}")
                    if sub:
                        out[a.asname or a.name] = (sub, None)
                    elif f := resolve_dotted(mod):
                        out[a.asname or a.name] = (f, a.name)
            elif isinstance(n, ast.Import):
                for a in n.names:
                    if a.name.startswith("juli_backend") and (f := resolve_dotted(a.name)):
                        out[a.asname or a.name] = (f, None)
        return out

    bindings: dict[str, dict[str, tuple[str, str | None]]] = {}
    upward_imports: list[dict] = []
    for _view, rel in VIEW:
        if not (rel.startswith(BE + "/") and rel.endswith(".py")):
            continue
        tree = parse(rel)
        if not tree:
            continue
        bindings[rel] = import_targets(rel, tree)
        lv_from = level_of(rel)
        if lv_from not in LEVELS:
            continue
        for target in sorted({f for f, _ in bindings[rel].values()} - {rel}):
            lv_to = level_of(target)
            if lv_to in LEVELS and LEVELS.index(lv_to) > LEVELS.index(lv_from):
                upward_imports.append(
                    dict(
                        importer=rel,
                        importer_module=module_of(rel),
                        importer_level=lv_from,
                        imported=target,
                        imported_module=module_of(target),
                        imported_level=lv_to,
                    )
                )

    # ---------------------------------------------------------------- routes
    def ev(n, consts):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            return n.value
        if isinstance(n, ast.Name):
            return consts.get(n.id)
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            a, b = ev(n.left, consts), ev(n.right, consts)
            return a + b if a is not None and b is not None else None
        if isinstance(n, ast.JoinedStr):
            out = ""
            for v in n.values:
                if isinstance(v, ast.Constant):
                    out += v.value
                else:
                    x = ev(v.value, consts)
                    out += x if x is not None else "{p}"
            return out
        return None

    def module_consts(rel: str, depth: int = 0) -> dict[str, str]:
        """String constants a file defines at module level, plus those it re-exports.

        ``from x import NAME`` is followed (up to a few hops) so a path constant defined in a
        service and imported by the route file resolves. Only absolute imports are followed.
        """
        tree = parse(rel) if rel in TRACKED_SET else None
        if not tree:
            return {}
        out: dict[str, str] = {}
        for n in tree.body:
            if isinstance(n, ast.ImportFrom) and n.module and not n.level and depth < 4:
                for cand in (as_file(n.module), as_file(n.module + ".__init__")):
                    if cand in TRACKED_SET:
                        src = module_consts(cand, depth + 1)
                        for a in n.names:
                            if a.name in src:
                                out[a.asname or a.name] = src[a.name]
                        break
            elif (
                isinstance(n, ast.Assign)
                and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name)
            ):
                x = ev(n.value, out)
                if x is not None:
                    out[n.targets[0].id] = x
        return out

    routes = []
    unresolved_routes = []
    for rel in (
        rel for view, rel in VIEW if view.startswith(f"{BE}/api/routes/") and view.endswith(".py")
    ):
        tree = parse(rel)
        if not tree:
            continue
        consts, pre = module_consts(rel), {}
        for n in tree.body:
            if (
                isinstance(n, ast.Assign)
                and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name)
            ):
                v = n.value
                if isinstance(v, ast.Call) and getattr(v.func, "id", "") == "APIRouter":
                    pre[n.targets[0].id] = (
                        next((ev(k.value, consts) for k in v.keywords if k.arg == "prefix"), "")
                        or ""
                    )
                else:
                    x = ev(v, consts)
                    if x is not None:
                        consts[n.targets[0].id] = x
        imps = py_imports(tree)
        svcs = sorted(
            {
                m[9:]
                for mod, _ in imps
                if (m := module_of_import(mod)) and m.startswith("services.") and m[9:] in svc_files
            }
        )
        direct_tables = tables_from_imports(imps)
        fname = Path(rel).stem
        # ``router.get(path)(module.fn)``: a handler a domain serves but the old route module
        # still registers (split Phase 2). The handler is read from the domain file it names.
        alias_of = {
            a.asname or a.name: f"{n.module}.{a.name}"
            for n in tree.body
            if isinstance(n, ast.ImportFrom) and n.module
            for a in n.names
        }
        registered: list[tuple[ast.AST, ast.expr]] = []
        for c in ast.walk(tree):
            if (
                isinstance(c, ast.Call)
                and isinstance(c.func, ast.Call)
                and isinstance(c.func.func, ast.Attribute)
                and c.func.func.attr in ("get", "post", "put", "patch", "delete")
                and len(c.args) == 1
                and isinstance(c.args[0], ast.Attribute)
                and isinstance(c.args[0].value, ast.Name)
                and c.args[0].value.id in alias_of
            ):
                target = alias_of[c.args[0].value.id]
                seen: set[str] = set()
                while target in SHIMS and target not in seen:  # a shim names the moved file
                    seen.add(target)
                    target = SHIMS[target]
                dtree = parse(as_file(target))
                fn = next(
                    (
                        f
                        for f in (dtree.body if dtree else [])
                        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and f.name == c.args[0].attr
                    ),
                    None,
                )
                if fn:
                    registered.append((fn, c.func))
        for n in [*ast.walk(tree), *(f for f, _ in registered)]:
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            decorators = [*n.decorator_list, *(d for f, d in registered if f is n)]
            for d in decorators:
                if (
                    isinstance(d, ast.Call)
                    and isinstance(d.func, ast.Attribute)
                    and d.func.attr in ("get", "post", "put", "patch", "delete")
                ):
                    rname = getattr(d.func.value, "id", "?")
                    p = (
                        ev(d.args[0], consts)
                        if d.args
                        else next((ev(k.value, consts) for k in d.keywords if k.arg == "path"), "")
                    )
                    if p is None:
                        # A path no static read resolves is not a route: list it apart.
                        unresolved_routes.append(
                            dict(
                                method=d.func.attr.upper(),
                                file=fname,
                                fn=n.name,
                                module=module_of(rel),
                                path_expr=ast.unparse(d.args[0]) if d.args else "path=...",
                            )
                        )
                        continue
                    base = "" if fname.startswith(("webhook_", "debug_")) else "/v1"
                    path = base + (pre.get(rname, "") or "") + p
                    via = set()
                    for s in svcs:
                        via |= svc_tables.get(s, set())
                    routes.append(
                        dict(
                            method=d.func.attr.upper(),
                            path=path,
                            file=fname,
                            fn=n.name,
                            module=module_of(rel),
                            platform=file_tag(rel) or "shared",
                            services=svcs,
                            tables_direct=sorted(direct_tables),
                            tables_via_services=sorted(via - direct_tables),
                        )
                    )

    # ---------------------------------------------------------------- workers
    tasks, beat = [], []
    for view, rel in VIEW:
        if not (view.startswith(f"{BE}/workers/") and view.endswith(".py")):
            continue
        tree = parse(rel)
        if tree:
            consts = {
                t.id: n.value.value
                for n in tree.body
                if isinstance(n, ast.Assign)
                and isinstance(n.value, ast.Constant)
                and isinstance(n.value.value, str)
                for t in n.targets
                if isinstance(t, ast.Name)
            }
            for n in ast.walk(tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for d in n.decorator_list:
                        s = ast.unparse(d)
                        if re.search(r"\.task\b|shared_task", s):
                            nm = re.search(r"name\s*=\s*['\"]([^'\"]+)", s)
                            nc = re.search(r"name\s*=\s*([A-Z_][A-Z0-9_]*)", s)
                            tname = (
                                nm.group(1)
                                if nm
                                else consts.get(nc.group(1), n.name)
                                if nc
                                else n.name
                            )
                            tasks.append(
                                dict(
                                    task=tname,
                                    fn=n.name,
                                    file=rel,
                                    module=module_of(rel),
                                    platform=file_tag(rel) or "shared",
                                )
                            )
            # beat entries: ``"name": {"task": "...", "schedule": crontab(...)}`` anywhere in a
            # dict literal (AST, so a long comment or a comma inside crontab() never cuts it)
            for n in ast.walk(tree):
                if not isinstance(n, ast.Dict):
                    continue
                for k, v in zip(n.keys, n.values, strict=True):
                    if not (isinstance(k, ast.Constant) and isinstance(v, ast.Dict)):
                        continue
                    body = {
                        kk.value: vv
                        for kk, vv in zip(v.keys, v.values, strict=True)
                        if isinstance(kk, ast.Constant)
                    }
                    task = body.get("task")
                    if not (isinstance(task, ast.Constant) and isinstance(task.value, str)):
                        continue
                    sched = body.get("schedule")
                    beat.append(
                        dict(
                            entry=str(k.value),
                            task=task.value,
                            schedule=ast.unparse(sched) if sched is not None else "",
                            file=rel,
                            **beat_times(sched),
                        )
                    )

    # ---------------------------------------------------------------- migrations
    revs, downs = {}, set()
    for rel in TRACKED:
        if rel.startswith(f"{BE}/database/migrations/versions/") and rel.endswith(".py"):
            src = read(rel)
            r = re.search(r"^revision\s*(?::\s*\w+)?\s*=\s*['\"]([^'\"]+)", src, re.M)
            d = re.search(r"^down_revision\s*(?::[^=]+)?=\s*(.+)$", src, re.M)
            if r:
                revs[r.group(1)] = rel
                if d:
                    downs |= set(re.findall(r"['\"]([^'\"]+)['\"]", d.group(1)))
    heads = sorted(set(revs) - downs)
    migrations = dict(count=len(revs), heads=heads)

    # ------------------------------------------------------ web: pages, TS imports, API paths
    API_PREFIXES = CFG.get("web", {}).get("api_prefixes", ["__none__"])
    LIT = re.compile(
        r"[`\"'](/v1/[^`\"'\s?#]*|/(?:" + "|".join(API_PREFIXES) + r")(?:/[^`\"'\s?#]*)?)"
    )

    def norm_lit(s: str) -> str:
        s = s if s.startswith("/v1") else "/v1" + s
        s = re.sub(r"\$\{[^}]*\}", "*", s)
        return s.rstrip("/") or s

    route_rx = []
    for r in routes:
        pat = re.escape(r["path"].rstrip("/"))
        pat = re.sub(r"\\\{[^}]*\\\}", r"[^/]+", pat)
        route_rx.append((re.compile("^" + pat + "$"), r))

    match_cache: dict[str, list[dict]] = {}

    def match_routes(lit: str) -> list[dict]:
        # a literal with * stands for a runtime value: compare segment by segment
        if lit not in match_cache:
            probe = lit.replace("*", "X0")
            match_cache[lit] = [r for rx, r in route_rx if rx.match(probe)]
        return match_cache[lit]

    def ts_resolve(spec: str, frm: str, app_root: str) -> str | None:
        if spec.startswith("@/"):
            base = f"{app_root}/src/{spec[2:]}"
        elif spec.startswith("."):
            base = str(Path(frm).parent / spec)
            base = (
                str(Path(base).resolve().relative_to(ROOT))
                if (ROOT / base).resolve().is_relative_to(ROOT)
                else base
            )
        else:
            return None
        for cand in (base, base + ".ts", base + ".tsx", base + "/index.ts", base + "/index.tsx"):
            if cand in TRACKED_SET:
                return cand
        return None

    TRACKED_SET = set(TRACKED)
    CALL = re.compile(r"""\(\s*["'](GET|POST|PUT|PATCH|DELETE)["']\s*,\s*[`"'](/[^`"'?]*)""")
    IMP = re.compile(
        r"""(?:import|export)\s[^'"]*?from\s*['"]([^'"]+)['"]|import\(\s*['"]([^'"]+)['"]\s*\)"""
    )
    ts_cache: dict[str, tuple[list[str], set[str]]] = {}

    CONST_RX = re.compile(r"""(?:export\s+)?const\s+(\w+)\s*=\s*[`"'](/v1/[^`"'$]*)[`"']""")
    CONSTS: dict[str, str] = {}
    for _rel in TRACKED:
        if _rel.startswith(
            ("apps/demo/src/", "apps/connector/src/", "apps/landing/")
        ) and _rel.endswith((".ts", ".tsx")):
            for _m in CONST_RX.finditer(read(_rel)):
                CONSTS.setdefault(_m.group(1), _m.group(2))
    HELPER_RX = re.compile(
        r"""(?:const|function)\s+(\w+)\s*=?\s*\([^)]*\)\s*(?::\s*\w+\s*)?(?:=>|\{\s*return)\s*`(/[^`]*)`"""
    )
    HELPERS: dict[str, str] = {}
    for _rel in TRACKED:
        if _rel.startswith(("apps/demo/src/", "apps/connector/src/")) and _rel.endswith(
            (".ts", ".tsx")
        ):
            for _m in HELPER_RX.finditer(read(_rel)):
                HELPERS.setdefault(_m.group(1), re.sub(r"\$\{[^}]*\}", "*", _m.group(2)))
    HCALL_RX = re.compile(r"\$\{(\w+)\([^)]*\)\}")
    REL_RX = re.compile(r"""[`"'](/[a-z][a-z0-9_\-]*(?:/[a-z0-9_\-*{}]+)*)[`"'?]""")
    METHOD_NEAR = re.compile(r"""method:\s*["'](GET|POST|PUT|PATCH|DELETE)["']""")
    TPL_RX = re.compile(r"`\$\{(\w+)\}(/[^`]*)?`")

    def ts_info(rel: str, app_root: str):
        if rel not in ts_cache:
            src = read(rel)
            src = HCALL_RX.sub(lambda m: HELPERS.get(m.group(1), m.group(0)), src)
            src = TPL_RX.sub(
                lambda m: (
                    "`" + CONSTS[m.group(1)] + (m.group(2) or "") + "`"
                    if m.group(1) in CONSTS
                    else m.group(0)
                ),
                src,
            )
            deps = []
            for m in IMP.finditer(src):
                t = ts_resolve(m.group(1) or m.group(2), rel, app_root)
                if t:
                    deps.append(t)
            lits = {norm_lit(m.group(1)) for m in LIT.finditer(src)}
            rels = {
                (m.group(1), re.sub(r"\$\{[^}]*\}", "*", m.group(2)).rstrip("/"))
                for m in CALL.finditer(src)
            }
            flat = re.sub(r"\$\{[^}]*\}", "*", src)
            for m in REL_RX.finditer(flat):
                near = METHOD_NEAR.search(flat, m.end(), m.end() + 160)
                rels.add((near.group(1) if near else "ANY", m.group(1).rstrip("/")))
            ts_cache[rel] = (deps, lits, rels)
        return ts_cache[rel]

    def page_url(rel: str, app_dir: str) -> str:
        parts = Path(rel[len(app_dir) :]).parent.parts
        segs = []
        for p in parts:
            if p.startswith("(") and p.endswith(")"):
                continue
            if p.startswith("[") and p.endswith("]"):
                p = ":" + p.strip("[].")
            segs.append(p)
        return "/" + "/".join(segs)

    pages = []
    route_callers: dict[str, set[str]] = defaultdict(set)
    SHELL_SHARE = CFG.get("web", {}).get("shell_share", 0.6)
    for app in CFG.get("web", {}).get("apps", []):
        app_root, app_dir = app["root"], app["root"] + "/src/app/"
        labels = app.get("labels", {})
        reach = {}
        for rel in sorted(
            t for t in TRACKED if t.startswith(app_dir) and re.search(r"/page\.(tsx|ts|jsx)$", t)
        ):
            seen, stack = set(), [rel]
            d = Path(rel).parent
            while str(d).startswith(app_dir.rstrip("/")):
                for lay in ("layout.tsx", "layout.ts"):
                    if f"{d}/{lay}" in TRACKED_SET:
                        stack.append(f"{d}/{lay}")
                d = d.parent
            while stack:
                f = stack.pop()
                if f in seen or not f.startswith(app_root):
                    continue
                seen.add(f)
                stack.extend(ts_info(f, app_root)[0])
            reach[rel] = seen
        count = Counter(f for seen in reach.values() for f in seen)
        shell = {f for f, c in count.items() if len(reach) > 4 and c > SHELL_SHARE * len(reach)}

        shell_bases = set()
        for f in shell:
            shell_bases |= {x for x in ts_info(f, app_root)[1] if x.startswith("/v1/")}
        scopes = app.get("scopes", [])

        def in_scope(base, url):
            for sc in scopes:
                if url.startswith(sc["url_prefix"]):
                    return base.startswith(sc["api_prefix"])
            return not any(base.startswith(sc["api_prefix"]) for sc in scopes)

        def routes_of(file_set, url=""):
            lits, rels = set(), set()
            for f in file_set:
                _, ls, rs = ts_info(f, app_root)
                lits |= ls
                rels |= rs
            hit, unmatched = set(), []
            for lit in sorted(lits):
                hs = match_routes(lit)
                hit |= {f"{h['method']} {h['path']}" for h in hs}
                if not hs:
                    unmatched.append(lit)
            direct = set(hit)
            bases = {
                x
                for x in lits | shell_bases
                if x.startswith("/v1/") and (url == "" or in_scope(x, url))
            }
            for meth, rp in rels:
                for bse in bases:
                    hit |= {
                        f"{h['method']} {h['path']}"
                        for h in match_routes(bse + rp)
                        if meth in (h["method"], "ANY")
                    }
            return hit, unmatched, direct

        shell_hit, _, _ = routes_of(shell)
        for key in shell_hit:
            route_callers[key].add(f"{app['name']}:(app shell)")
        if shell:
            pages.append(
                dict(
                    app=app["name"],
                    url="(app shell)",
                    label="loaded on every page",
                    file="",
                    files_reached=len(shell),
                    routes=sorted(shell_hit),
                    unmatched_paths=[],
                    module=None,
                    own_files=len(shell),
                )
            )
        for rel, seen in reach.items():
            own = seen - shell
            hop = {d for f in own for d in ts_info(f, app_root)[0]}
            url = page_url(rel, app_dir)
            hit, unmatched, _ = routes_of(own | hop, url)
            own_hit, _, own_direct = routes_of(own, url)
            for key in hit:
                route_callers[key].add(f"{app['name']}:{url}")
            top = url.strip("/").split("/")[0] if url != "/" else ""
            pages.append(
                dict(
                    app=app["name"],
                    url=url,
                    label=labels.get(url) or labels.get("/" + top, ""),
                    file=rel,
                    files_reached=len(seen),
                    own_files=len(own),
                    routes=sorted(hit),
                    routes_direct=sorted(own_hit),
                    clients=sorted(f for f in hop - own if f in shell),
                    unmatched_paths=unmatched[:30],
                    module=module_of(rel),
                )
            )

    # connector
    conn_routes = set()
    for rel in TRACKED:
        if (
            rel.startswith("apps/connector/src/")
            and rel.endswith((".ts", ".tsx"))
            and ".test." not in rel
        ):
            for m in LIT.finditer(read(rel)):
                for h in match_routes(norm_lit(m.group(1))):
                    key = f"{h['method']} {h['path']}"
                    conn_routes.add(key)
                    route_callers[key].add("connector")

    for r in routes:
        r["callers"] = sorted(route_callers.get(f"{r['method']} {r['path']}", []))

    # ---------------------------------------------------------------- stack
    def py_deps(rel):
        try:
            d = tomllib.loads(read(rel))
        except tomllib.TOMLDecodeError:
            return {}
        out = {}
        for spec in d.get("project", {}).get("dependencies", []):
            m = re.match(r"([A-Za-z0-9_.\-\[\]]+)\s*(.*)", spec)
            if m:
                out[m.group(1).split("[")[0]] = m.group(2)
        return {"python": d.get("project", {}).get("requires-python", ""), "deps": out}

    def js_deps(rel):
        try:
            d = json.loads(read(rel))
        except json.JSONDecodeError:
            return {}
        return {"deps": d.get("dependencies", {}), "dev": d.get("devDependencies", {})}

    stack = {"backend": py_deps("backend/pyproject.toml")}
    for app in ("apps/demo", "apps/landing", "apps/connector"):
        stack[app] = js_deps(f"{app}/package.json")
    for pkg in sorted(
        {
            t.split("/")[1]
            for t in TRACKED
            if t.startswith("packages/") and t.endswith("package.json")
        }
    ):
        stack[f"packages/{pkg}"] = js_deps(f"packages/{pkg}/package.json")
    root_pkg = json.loads(read("package.json") or "{}")
    stack["workspace"] = {
        "packageManager": root_pkg.get("packageManager", ""),
        "node": read(".nvmrc").strip(),
    }
    ci = sorted(t for t in TRACKED if t.startswith(".github/workflows/") and t.endswith(".yml"))
    services_ci = Counter(
        re.findall(r"image:\s*([\w./-]+:[\w.-]+)", "\n".join(read(t) for t in ci))
    )
    stack["ci_services"] = dict(services_ci)
    stack["ci_workflows"] = [Path(t).name for t in ci]

    # ------------------------------------------- job reads/writes and read-before-write (ETL-V4)
    # A beat job's tables: the read and write sites of its task function and of every function
    # it reaches by name (same file, a name it imports, or a method of a file it imports), up to
    # JOB_DEPTH calls deep. Static and best effort: a call through a variable is not followed.
    funcs: dict[str, dict[str, list[str]]] = {}
    for rel, info in access_files.items():
        by_short: dict[str, list[str]] = defaultdict(list)
        for qual in info["calls_in"]:
            by_short[qual.split(".")[-1]].append(qual)
        funcs[rel] = by_short
    sites_w: dict[tuple[str, str], set[str]] = defaultdict(set)
    sites_r: dict[tuple[str, str], set[str]] = defaultdict(set)
    for rel, info in access_files.items():
        for fn, _op, t in info["writes"]:
            sites_w[(rel, fn)].add(t)
        for fn, t in info["reads"]:
            sites_r[(rel, fn)].add(t)

    used_cache: dict[str, dict[str, set[str]]] = {}

    def names_used(rel: str) -> dict[str, set[str]]:
        """Per function: names it calls or passes on (a callback such as ``rebuild_fn=f``), and
        ``module.attr`` attributes of an imported module."""
        if rel not in used_cache:
            binds = bindings.get(rel, {})
            out: dict[str, set[str]] = {}
            for qual, scope in _scopes(parse(rel)):
                names = set(access_files[rel]["calls_in"].get(qual, ()))
                for n in _scope_nodes(scope):
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                        names.add(n.id)
                    elif (
                        isinstance(n, ast.Attribute)
                        and isinstance(n.value, ast.Name)
                        and binds.get(n.value.id, ("", ""))[1] is None
                    ):
                        names.add(n.attr)
                out[qual] = names
            used_cache[rel] = out
        return used_cache[rel]

    def callees(rel: str, qual: str) -> set[tuple[str, str]]:
        out: set[tuple[str, str]] = set()
        binds = bindings.get(rel, {})
        imported = {f for f, _ in binds.values()}
        for name in names_used(rel).get(qual, ()):
            if name in funcs[rel]:
                out |= {(rel, q) for q in funcs[rel][name]}
                continue
            if name in binds:
                f, sym = binds[name]
                for _hop in range(3):  # a package __init__ re-exporting the symbol
                    if sym is None or sym in funcs.get(f, {}):
                        break
                    if sym in bindings.get(f, {}):
                        f, sym = bindings[f][sym]
                    else:
                        break
                if sym and f in funcs and sym in funcs[f]:
                    out |= {(f, q) for q in funcs[f][sym]}
                continue
            for f in imported:  # module.func() or obj.method() of an imported file
                if f in funcs and name in funcs[f]:
                    out |= {(f, q) for q in funcs[f][name]}
        return out

    task_fn = {t["task"]: (t["file"], t["fn"]) for t in tasks}
    for b in beat:
        reads_, writes_ = set(), set()
        start = task_fn.get(b["task"])
        if start and start[0] in access_files:
            seen = {start}
            frontier = {start}
            for _ in range(JOB_DEPTH):
                frontier = {c for f in frontier for c in callees(*f)} - seen
                seen |= frontier
            for key in seen:
                reads_ |= sites_r.get(key, set())
                writes_ |= sites_w.get(key, set())
        b["reads"], b["writes"] = sorted(reads_), sorted(writes_)

    def vn_minute(t: str) -> int:
        h, m = t.split(":")
        return int(h) * 60 + int(m)

    # A reader is red for table T when its LAST run of the VN day comes before the first run of
    # a job that writes T: every read that day sees the day before the writer ran. A reader
    # that runs again after the writer (hourly, every 15 min) picks the new rows up the same day.
    read_before_write = []
    for rd in beat:
        if not rd["last_vn"]:
            continue
        for t in rd["reads"]:
            for wr in beat:
                if (
                    wr["task"] != rd["task"]
                    and wr["first_vn"]
                    and t in wr["writes"]
                    and vn_minute(wr["first_vn"]) > vn_minute(rd["last_vn"])
                ):
                    read_before_write.append(
                        dict(
                            reader=rd["entry"],
                            reader_vn=rd["last_vn"],
                            table=t,
                            writer=wr["entry"],
                            writer_vn=wr["first_vn"],
                        )
                    )
    read_before_write.sort(key=lambda x: (x["reader_vn"], x["reader"], x["table"], x["writer"]))
    stale_waivers = apply_rbw_waivers(
        read_before_write, CFG.get(RBW_WAIVERS, []), {b["entry"] for b in beat}
    )

    # ------------------------------------------------------------ checks
    page_rows = [p for p in pages if p["url"] != "(app shell)"]
    checks = dict(
        backend_files_without_module=sorted(backend_unowned),
        backend_files_in_two_modules=sorted(backend_double),
        routes_without_module=sorted(
            f"{r['method']} {r['path']}" for r in routes if not r["module"]
        ),
        tables_without_module=sorted(t["table"] for t in tables if not t["module"]),
        pages_without_module=sorted(f"{p['app']}:{p['url']}" for p in page_rows if not p["module"]),
        routes_without_caller=sorted(
            f"{r['method']} {r['path']}" for r in routes if not r["callers"]
        ),
        pages_without_api=sorted(f"{p['app']}:{p['url']}" for p in page_rows if not p["routes"]),
        migration_heads=heads,
        tables_with_multiple_writers={
            t: b["writer_files"] for t, b in table_access.items() if len(b["writer_files"]) > 1
        },
        # the one-writer gate's input (tests/unit/test_one_writer.py): real writers only
        tables_with_multiple_real_writers={
            t: real
            for t, b in table_access.items()
            if len(real := [f for f, k in b["writer_kinds"].items() if k == WRITER_REAL]) > 1
        },
        tables_written_never_read=sorted(
            t for t, b in table_access.items() if b["writer_files"] and not b["reader_files"]
        ),
        # "no statically visible writer", not an orphan: a dynamic or runtime-built write is
        # invisible to the extractor (ETL-V2 gap, renamed from tables_without_writer)
        tables_without_static_writer=sorted(
            t for t, b in table_access.items() if not b["writer_files"]
        ),
        dynamic_deletes=sorted(
            {
                f"{w['file']}:{w['function']}"
                for b in table_access.values()
                for w in b["write_sites"]
                if w["op"] == DYNAMIC_DELETE
            }
        ),
        modules_without_level=modules_without_level,
        upward_imports=sorted(upward_imports, key=lambda e: (e["importer"], e["imported"])),
        read_before_write=read_before_write,
        stale_waivers=stale_waivers,
    )
    task_platform = {t["task"]: t["platform"] for t in tasks}
    for b in beat:
        b["platform"] = task_platform.get(b["task"], "shared")
    for t in tables:
        sites = table_access.get(_tname(t), {}).get("write_sites", [])
        t["platform"], tagged, total, t["touched_by"] = vote(
            [file_tag(w["file"]) for w in sites if w.get("op") != DYNAMIC_DELETE]
        )
        t["platform_files"] = dict(tagged=tagged, total=total)
    counts = dict(
        modules=len(modules),
        routes=len(routes),
        tables=len(tables),
        pages=len(page_rows),
        services=len(services),
        tasks=len(tasks),
        beat=len(beat),
        migrations=migrations["count"],
        connector_routes=len(conn_routes),
    )
    routes.sort(key=lambda r: (r["path"], r["method"], r["file"], r["fn"]))
    tasks.sort(key=lambda t: (t["task"], t["file"]))
    beat.sort(key=lambda b: (b["entry"], b["file"]))
    target_cfg = tomllib.loads(read(TARGET_SNAPSHOT)) if read(TARGET_SNAPSHOT) else None
    data = dict(
        meta=dict(repos=CFG.get("repos", []), alembic_head=",".join(heads), levels=list(LEVELS)),
        counts=counts,
        modules=modules,
        services=services,
        service_edges=sorted([a, b, c] for (a, b), c in svc_edges.items()),
        routes=routes,
        unresolved_routes=sorted(
            unresolved_routes, key=lambda r: (r["file"], r["fn"], r["method"], r["path_expr"])
        ),
        tables=sorted(tables, key=lambda t: (t["schema"], t["table"], t["model"])),
        table_access=table_access,
        file_modules=sorted(file_modules),
        tasks=tasks,
        beat=beat,
        migrations=migrations,
        pages=pages,
        connector_routes=sorted(conn_routes),
        stack=stack,
        checks=checks,
        target_diff=target_diff(target_cfg, modules, tables, table_access),
    )
    data["platform_view"] = platform_view(data, target_cfg)
    return data


def dumps(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument("--config", default=None)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    root = Path(a.root).resolve()
    data = extract(root, Path(a.config) if a.config else None)
    out = Path(a.out) if a.out else root / DEFAULT_OUT
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(dumps(data), encoding="utf-8")
    print(
        " ".join(f"{k}={v}" for k, v in data["counts"].items())
        + f" head={data['meta']['alembic_head']}"
    )
    bad = {
        k: len(v)
        for k, v in data["checks"].items()
        if k.endswith(("without_module", "two_modules")) and v
    }
    print("ownership gaps:", bad or "none")


if __name__ == "__main__":
    main()
