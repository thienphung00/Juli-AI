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
import json
import re
import subprocess
import tomllib
from collections import Counter, defaultdict
from pathlib import Path

BE = "backend/src/juli_backend"
GENERATED_DIR = "docs/architecture/generated/"
DEFAULT_OUT = GENERATED_DIR + "architecture.json"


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


def extract(root: Path, config: Path | None = None) -> dict:
    ROOT = Path(root).resolve()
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

    BY_SHIM = {as_file(new): as_file(old) for old, new in SHIMS.items()}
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

    mod_files: Counter = Counter()
    backend_unowned, backend_double = [], []
    for rel in TRACKED:
        owners = owners_of(rel)
        # tests and our own output are not counted (the output would make the count chase itself)
        if not rel.startswith(("tests/", GENERATED_DIR)) and len(owners) == 1:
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

    def parse(rel: str):
        try:
            return ast.parse(read(rel))
        except SyntaxError:
            return None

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
        services.append(
            dict(
                service=pkg,
                files=len(rels),
                module=module_of(rels[0]),
                tables=sorted(tbls),
                imports=dict(deps),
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

    routes = []
    for rel in (
        rel for view, rel in VIEW if view.startswith(f"{BE}/api/routes/") and view.endswith(".py")
    ):
        tree = parse(rel)
        if not tree:
            continue
        consts, pre = {}, {}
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
                dtree = parse(as_file(alias_of[c.args[0].value.id]))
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
                    base = "" if fname.startswith(("webhook_", "debug_")) else "/v1"
                    path = base + (pre.get(rname, "") or "") + (p if p is not None else "{?}")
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
        src = read(rel)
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
                                dict(task=tname, fn=n.name, file=rel, module=module_of(rel))
                            )
        for m in re.finditer(
            r"['\"]([\w\-:. ]+)['\"]\s*:\s*\{\s*['\"]task['\"]\s*:\s*"
            r"['\"]([\w.]+)['\"](.{0,240}?)\}",
            src,
            re.S,
        ):
            sched = re.search(r"schedule['\"]\s*:\s*([^,\n]+)", m.group(3))
            beat.append(
                dict(
                    entry=m.group(1),
                    task=m.group(2),
                    schedule=(sched.group(1).strip() if sched else ""),
                    file=rel,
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
    )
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
    return dict(
        meta=dict(repos=CFG.get("repos", []), alembic_head=",".join(heads)),
        counts=counts,
        modules=modules,
        services=services,
        service_edges=sorted([a, b, c] for (a, b), c in svc_edges.items()),
        routes=routes,
        tables=sorted(tables, key=lambda t: (t["schema"], t["table"], t["model"])),
        tasks=tasks,
        beat=beat,
        migrations=migrations,
        pages=pages,
        connector_routes=sorted(conn_routes),
        stack=stack,
        checks=checks,
    )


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
