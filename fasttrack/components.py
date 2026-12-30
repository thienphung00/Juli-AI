"""Component map and rule list readers (stdlib only).

``fasttrack/components.toml`` maps a component to path globs, docs and rule ids;
``fasttrack/RULES.toml`` lists the owner rules. Glob syntax (fnmatch style, matched against a
repo-relative posix path): ``*`` stays inside one directory, ``**`` crosses directories,
``?`` is one character, ``{a,b}`` is alternation. A component matches a path when one of its
``paths`` globs matches and none of its ``exclude`` globs does.

Directory fallback (CF-4): a component may also list ``fallback`` globs (conventionally ``dir/*``,
one directory deep). They answer only for a file that no component's ``paths`` matches, so a new
file in a directory the component already owns is covered without editing components.toml, and
they never change who owns a file a ``paths`` glob already matches. A file in a directory no
component lists still has no owner (the map test fails on it and names ``closest_component``).

API (track t2 imports it): ``load_components``, ``component_of``, ``docs_for``, ``load_rules``.
"""

from __future__ import annotations

import functools
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

COMPONENTS_FILE = Path("fasttrack") / "components.toml"
RULES_FILE = Path("fasttrack") / "RULES.toml"


@dataclass(frozen=True)
class Component:
    name: str
    paths: tuple[str, ...] = ()
    docs: tuple[str, ...] = ()
    rules: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    layer: str = ""
    platform: str = ""
    description: str = ""
    keywords: tuple[str, ...] = ()
    ui: bool = False
    fallback: tuple[str, ...] = ()
    _fallback_re: tuple[re.Pattern[str], ...] = field(default=(), repr=False, compare=False)
    _paths_re: tuple[re.Pattern[str], ...] = field(default=(), repr=False, compare=False)
    _exclude_re: tuple[re.Pattern[str], ...] = field(default=(), repr=False, compare=False)

    def matches(self, path: str) -> bool:
        if not any(p.fullmatch(path) for p in self._paths_re):
            return False
        return not any(p.fullmatch(path) for p in self._exclude_re)

    def matches_fallback(self, path: str) -> bool:
        if not any(p.fullmatch(path) for p in self._fallback_re):
            return False
        return not any(p.fullmatch(path) for p in self._exclude_re)


@dataclass(frozen=True)
class Rule:
    id: str
    text: str
    terms: tuple[str, ...]
    source: str
    check: str = "none"
    components: tuple[str, ...] = ()


def glob_to_regex(glob: str) -> re.Pattern[str]:
    """Translate one glob to a compiled regex (``**`` crosses ``/``, ``{a,b}`` alternates)."""
    out: list[str] = []
    i = 0
    depth = 0
    n = len(glob)
    while i < n:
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


def load_components(root: str | Path) -> dict[str, Component]:
    """Read ``<root>/fasttrack/components.toml``; keys are component names (``[component.x]``)."""
    data = tomllib.loads((Path(root) / COMPONENTS_FILE).read_text(encoding="utf-8"))
    comps: dict[str, Component] = {}
    for name, body in data.get("component", {}).items():
        paths = tuple(body.get("paths", ()))
        exclude = tuple(body.get("exclude", ()))
        fallback = tuple(body.get("fallback", ()))
        comps[name] = Component(
            name=name,
            paths=paths,
            docs=tuple(body.get("docs", ())),
            rules=tuple(body.get("rules", ())),
            exclude=exclude,
            layer=str(body.get("layer", "")),
            platform=str(body.get("platform", "")),
            description=str(body.get("description", "")),
            keywords=tuple(str(k) for k in body.get("keywords", ())),
            ui=bool(body.get("ui", False)),
            fallback=fallback,
            _fallback_re=tuple(glob_to_regex(g) for g in fallback),
            _paths_re=tuple(glob_to_regex(g) for g in paths),
            _exclude_re=tuple(glob_to_regex(g) for g in exclude),
        )
    return comps


def owners_of(path: str, comps: dict[str, Component]) -> list[str]:
    """Every component whose globs match ``path`` (a healthy map returns exactly one)."""
    norm = (
        path.replace("\\", "/").lstrip("./") if path.startswith("./") else path.replace("\\", "/")
    )
    found = [name for name, comp in comps.items() if comp.matches(norm)]
    if found:
        return found
    return [name for name, comp in comps.items() if comp.matches_fallback(norm)]


def _literal_dir(glob: str) -> str:
    """The directory part of ``glob`` before its first wildcard (``a/b/{c,d}/**`` -> ``a/b``)."""
    head = re.split(r"[*?{]", glob, maxsplit=1)[0]
    return head.rsplit("/", 1)[0] if "/" in head else ""


def closest_component(path: str, comps: dict[str, Component]) -> tuple[str, str] | None:
    """``(component, directory)`` whose globs share the longest directory prefix with ``path``.

    A hint for a file nobody owns: the component to add a glob or ``fallback`` to. None when no
    component's globs share even the top-level directory (a brand-new area).
    """
    folder = path.replace("\\", "/").rsplit("/", 1)[0] if "/" in path else ""
    best: tuple[str, str] | None = None
    for name, comp in comps.items():
        for glob in (*comp.paths, *comp.fallback):
            prefix = _literal_dir(glob)
            if not prefix or not (folder == prefix or folder.startswith(prefix + "/")):
                continue
            if best is None or len(prefix) > len(best[1]):
                best = (name, prefix)
    return best


def component_of(path: str, comps: dict[str, Component]) -> str | None:
    """The single owning component of ``path``, or None when no component or several match."""
    found = owners_of(path, comps)
    return found[0] if len(found) == 1 else None


def docs_for(component: str, comps: dict[str, Component]) -> list[str]:
    """Docs a session in ``component`` should read (empty for an unknown component)."""
    comp = comps.get(component)
    return list(comp.docs) if comp else []


def load_rules(root: str | Path) -> list[Rule]:
    """Read ``<root>/fasttrack/RULES.toml`` (``[[rule]]`` tables) in file order."""
    data = tomllib.loads((Path(root) / RULES_FILE).read_text(encoding="utf-8"))
    return [
        Rule(
            id=str(r["id"]),
            text=str(r["text"]),
            terms=tuple(r.get("terms", ())),
            source=str(r.get("source", "")),
            check=str(r.get("check", "none")),
            components=tuple(r.get("components", ())),
        )
        for r in data.get("rule", [])
    ]


# ---------------------------------------------------------------------------------------------
# Test files: assigned by rule, not by glob (tests/** is in no component's ``paths``).
#   1. support/conftest/README/__init__ and the import-boundary fixtures belong to core;
#   2. a test belongs to the component owning most of the repo modules it imports
#      (``juli_backend.*``, ``fasttrack``, ``scripts``); a tie goes to the component listed first
#      in components.toml;
#   3. else a filename keyword (ordered table below, first match wins);
#   4. else an explicit entry in tests/COMPONENTS.toml.
# ---------------------------------------------------------------------------------------------

TESTS_EXPLICIT_FILE = Path("tests") / "COMPONENTS.toml"
SRC_PREFIX = "backend/src/"

#: (substring of the test path, component); first match wins. Specific names come before generic ones.
KEYWORDS: tuple[tuple[str, str], ...] = (
    ("analytics_agent", "chat"),
    ("juli_agent", "chat"),
    ("chat", "chat"),
    ("stock_alert", "shopee"),
    ("shopee", "shopee"),
    ("reviewer", "shopee"),
    ("sample_shop", "shopee"),
    ("tiktok", "tiktok"),
    ("apiwatch", "tiktok"),
    ("connector", "connector"),
    ("forecast", "forecast"),
    ("market", "market"),
    ("metric", "metrics"),
    ("registry", "metrics"),
    ("kpi_contract", "metrics"),
    ("action_card", "cards"),
    ("card", "cards"),
    ("diagnosis", "cards"),
    ("execution", "cards"),
    ("agent_run", "cards"),
    ("ingest", "data"),
    ("backfill", "data"),
    ("etl", "data"),
    ("aggregate", "data"),
    ("celery", "jobs"),
    ("worker", "jobs"),
    ("beat", "jobs"),
    ("landing", "landing"),
    ("seo", "landing"),
    ("demo", "demo"),
    ("fasttrack", "pipeline"),
    ("pipeline", "pipeline"),
    ("agent_runtime", "pipeline"),
    ("ratchet", "pipeline"),
    ("alembic", "core"),
    ("migration", "core"),
    ("rls", "core"),
    ("tenant", "core"),
    ("consent", "core"),
    ("privacy", "core"),
)


@functools.lru_cache(maxsize=4)
def _prefix_index(tracked: frozenset[str]) -> dict[str, tuple[str, ...]]:
    """Every tracked file and directory prefix -> up to 50 tracked files at or below it."""
    index: dict[str, list[str]] = {}
    for f in sorted(tracked):
        parts = f.split("/")
        for i in range(1, len(parts) + 1):
            bucket = index.setdefault("/".join(parts[:i]), [])
            if len(bucket) < 50:
                bucket.append(f)
    return {k: tuple(v) for k, v in index.items()}


def _module_file(module: str, tracked: frozenset[str]) -> str | None:
    """Tracked file for a dotted module name of this repo, or None."""
    rel = module.replace(".", "/")
    for base in (SRC_PREFIX, ""):
        for cand in (f"{base}{rel}.py", f"{base}{rel}/__init__.py"):
            if cand in tracked:
                return cand
    return None


_IMPORT = re.compile(
    r"^[ \t]*(?:from[ \t]+([\w.]+)[ \t]+import[ \t]+(\([^)]*\)|[^\n]*)|import[ \t]+([\w., \t]+))",
    re.M,
)


def _imports(source: str) -> list[str]:
    """Dotted module names a file imports (regex scan: a full ast walk of 1200 tests is too slow)."""
    mods: list[str] = []
    for frm, names, plain in _IMPORT.findall(source):
        if frm:
            mods.append(frm)
            for raw in names.strip("() \t").replace("\n", ",").split(","):
                name = raw.split(" as ")[0].split("#")[0].strip()
                if name.isidentifier():
                    mods.append(f"{frm}.{name}")
        elif plain:
            mods.extend(x.split(" as ")[0].strip() for x in plain.split(","))
    return mods


_REF = re.compile(
    r"""["'/ ]((?:fasttrack|infra|apps|docs|scripts|packages|\.github|\.claude|\.cursor|"""
    r"""backend/src/juli_backend|ios|eval)/[A-Za-z0-9_./-]*[A-Za-z0-9_])"""
)


def _path_refs(source: str) -> set[str]:
    """Repo paths a test names in strings (used only when its imports give no component)."""
    return {m.group(1).rstrip("/") for m in _REF.finditer(source)}


def load_test_assignments(root: str | Path) -> dict[str, str]:
    """``tests/COMPONENTS.toml``: ``[assign]`` maps a test path (or glob) to a component."""
    path = Path(root) / TESTS_EXPLICIT_FILE
    if not path.is_file():
        return {}
    return {
        str(k): str(v)
        for k, v in tomllib.loads(path.read_text(encoding="utf-8")).get("assign", {}).items()
    }


def _fixed_core(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path.startswith("tests/support/") or name in {
        "conftest.py",
        "README.md",
        "__init__.py",
        "COMPONENTS.toml",
    }


def assign_test(
    path: str,
    comps: dict[str, Component],
    root: str | Path,
    tracked: frozenset[str],
    explicit: dict[str, str] | None = None,
    source: str | None = None,
) -> tuple[str | None, str]:
    """``(component, how)`` for a file under ``tests/``; how is core-fixed, import, keyword, explicit,
    fallback (the directory fallback of components.toml, tried last) or none.

    ``source`` replaces reading the file (a probe path that does not exist yet).
    """
    if _fixed_core(path):
        return "core", "core-fixed"
    explicit = load_test_assignments(root) if explicit is None else explicit
    if path.endswith(".py") and path.rsplit("/", 1)[-1].startswith("test_"):
        votes: dict[str, int] = {}
        if source is None:
            source = (Path(root) / path).read_text(encoding="utf-8", errors="replace")
        for mod in _imports(source):
            if not (mod.startswith(("juli_backend", "fasttrack", "scripts"))):
                continue
            target = _module_file(mod, tracked)
            if (
                target is None
                or target in {"backend/src/juli_backend/__init__.py"}
                or (target.endswith("/__init__.py") and target.count("/") <= 4)
            ):
                continue
            owner = component_of(target, comps)
            if owner:
                votes[owner] = votes.get(owner, 0) + 1
        if not votes:
            for ref in _path_refs(source):
                hits = _prefix_index(tracked).get(ref, ())
                owners = {component_of(f, comps) for f in hits} - {None}
                if len(owners) == 1:
                    owner = owners.pop()
                    votes[owner] = votes.get(owner, 0) + 1
        if votes:
            order = list(comps)
            best = sorted(votes, key=lambda c: (-votes[c], order.index(c)))[0]
            return best, "import"
    lowered = path.lower()
    tokens = [x for x in re.split(r"[^a-z0-9]+", lowered) if x]
    for word, comp in KEYWORDS:
        hit = word in lowered if "_" in word else any(tok.startswith(word) for tok in tokens)
        if hit and comp in comps:
            return comp, "keyword"
    for pattern, comp in explicit.items():
        if glob_to_regex(pattern).fullmatch(path):
            return comp, "explicit"
    fallback = [n for n, c in comps.items() if c.matches_fallback(path)]
    if len(fallback) == 1:
        return fallback[0], "fallback"
    return None, "none"


# ---------------------------------------------------------------------------------------------
# Features (the conformance matrix rows): ``[feature.<id>]`` tables in components.toml.
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Feature:
    id: str
    component: str
    capabilities: tuple[str, ...]
    #: platform -> "pending: <reason>" or "unsupported: <reason>" for a cell the capability registry
    #: does not support; a supported cell has no entry.
    declared: tuple[tuple[str, str], ...] = ()


def load_features(root: str | Path) -> list[Feature]:
    data = tomllib.loads((Path(root) / COMPONENTS_FILE).read_text(encoding="utf-8"))
    return [
        Feature(
            id=fid,
            component=str(body.get("component", "")),
            capabilities=tuple(body.get("capabilities", ())),
            declared=tuple(sorted((str(k), str(v)) for k, v in body.get("declared", {}).items())),
        )
        for fid, body in data.get("feature", {}).items()
    ]
