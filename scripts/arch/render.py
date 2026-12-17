"""Render architecture.json into one self-contained docs/architecture/generated/index.html.

Usage: python scripts/arch/render.py [--in <architecture.json>] [--out <index.html>]

The page draws its module map, dependency graph and tables (inline SVG and HTML) from the
embedded data, with no network access, so the same template works for any repo. Output is
deterministic: the same JSON always gives the same bytes.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_IN = "docs/architecture/generated/architecture.json"
DEFAULT_OUT = "docs/architecture/generated/index.html"


def _tname(t: dict) -> str:
    return (t["schema"] + "." if t["schema"] != "public" else "") + t["table"]


UNASSIGNED = "unassigned"
TAG_MAX = 4


def _tag(name: str, cls: str = "m") -> str:
    return f'<span class="tag {cls}">{escape(name)}</span>'


def _tags(mods: list[str]) -> str:
    out = "".join(_tag(m) for m in mods[:TAG_MAX])
    return out + (_tag(f"+{len(mods) - TAG_MAX}") if len(mods) > TAG_MAX else "")


def _new_node() -> dict:
    return {"dirs": {}, "files": []}


def _insert(root: dict, path: str, mod: str | None) -> None:
    parts = path.split("/")
    node = root
    for d in parts[:-1]:
        node = node["dirs"].setdefault(d, _new_node())
    node["files"].append((parts[-1], mod))


def _stats(node: dict) -> tuple[set[str], int, int]:
    """Modules under the node, files without a module, and total files (recursive)."""
    mods = {m for _, m in node["files"] if m}
    red = sum(1 for _, m in node["files"] if not m)
    total = len(node["files"])
    for child in node["dirs"].values():
        cm, cr, ct = _stats(child)
        mods |= cm
        red += cr
        total += ct
    return mods, red, total


def _render_node(node: dict) -> str:
    out: list[str] = []
    for name in sorted(node["dirs"]):
        child = node["dirs"][name]
        label = name
        # Fold a chain of folders that hold no files into one line (a/b/c/).
        while not child["files"] and len(child["dirs"]) == 1:
            (sub,) = child["dirs"]
            label += "/" + sub
            child = child["dirs"][sub]
        mods, red, total = _stats(child)
        cls = "dir bad-dir" if red else "dir"
        tags = _tags(sorted(mods)) + (_tag(f"{red} no module", "r") if red else "")
        out.append(
            f'<details class="{cls}"><summary><b>{escape(label)}/</b> '
            f'<span class="n">{total}</span> {tags}</summary>{_render_node(child)}</details>'
        )
    several = len({m for _, m in node["files"] if m}) > 1
    if node["files"]:
        out.append('<ul class="files">')
        for name, mod in sorted(node["files"], key=lambda f: (f[0], f[1] or "")):
            if not mod:
                out.append(f'<li class="nomod">{escape(name)} {_tag("no module", "r")}</li>')
            elif several:
                out.append(f"<li>{escape(name)} {_tag(mod)}</li>")
            else:
                out.append(f"<li>{escape(name)}</li>")
        out.append("</ul>")
    return "".join(out)


def render_tree(data: dict) -> str:
    """Folder tree per target repo from ``file_modules``; "" when the JSON has none.

    A file with a module goes in that module's repo. A file with no module (null) goes in its
    natural folder when that folder exists under a repo tree, else in the red unassigned group.
    """
    fm = data.get("file_modules")
    if not fm:
        return ""
    repo_of = {m["module"]: m.get("repo") for m in data["modules"]}
    repos = list(data["meta"]["repos"])
    trees: dict[str, dict] = defaultdict(_new_node)
    dirs_of: dict[str, set[str]] = defaultdict(set)
    orphans: list[str] = []
    for path, mod in sorted(fm, key=lambda x: x[0]):
        repo = repo_of.get(mod) if mod else None
        if mod and repo:
            _insert(trees[repo], path, mod)
            parts = path.split("/")
            for i in range(1, len(parts)):
                dirs_of[repo].add("/".join(parts[:i]))
        else:
            orphans.append(path)
    for path in orphans:
        parts = path.split("/")
        home = UNASSIGNED
        for i in range(len(parts) - 1, 0, -1):
            folder = "/".join(parts[:i])
            hit = next(
                (r for r in sorted(dirs_of, key=_order(repos)) if folder in dirs_of[r]), None
            )
            if hit:
                home = hit
                break
        _insert(trees[home], path, None)
    order = [r for r in repos if r in trees] + sorted(r for r in trees if r not in repos)
    order = [r for r in order if r != UNASSIGNED] + ([UNASSIGNED] if UNASSIGNED in trees else [])
    out = ['<h2 id="files">Files by repo and module</h2><div class="tree">']
    for r in order:
        mods, red, total = _stats(trees[r])
        cls = "repo bad-dir" if red else "repo"
        tags = _tags(sorted(mods)) + (_tag(f"{red} no module", "r") if red else "")
        out.append(
            f'<details class="{cls}" data-repo="{escape(r)}" open><summary><b>{escape(r)}</b> '
            f'<span class="n">{total} files</span> {tags}</summary>'
            f"{_render_node(trees[r])}</details>"
        )
    out.append("</div>")
    return "".join(out)


def _order(repos: list[str]):
    return lambda r: (repos.index(r) if r in repos else len(repos), r)


def render(data: dict) -> str:
    svc_module = {s["service"]: s["module"] for s in data["services"]}
    mod_edges: Counter = Counter()
    inbound: Counter = Counter()
    for a, b, c in data["service_edges"]:
        inbound[b] += c
        ma, mb = svc_module.get(a), svc_module.get(b)
        if ma and mb and ma != mb:
            mod_edges[(ma, mb)] += c

    route_by_key = {f"{r['method']} {r['path']}": r for r in data["routes"]}
    table_routes: dict[str, set[str]] = defaultdict(set)
    table_services: dict[str, set[str]] = defaultdict(set)
    for r in data["routes"]:
        for t in r["tables_direct"] + r["tables_via_services"]:
            table_routes[t].add(f"{r['method']} {r['path']}")
    for s in data["services"]:
        for t in s["tables"]:
            table_services[t].add(s["service"])

    def page_row(p: dict) -> dict:
        svcs: set[str] = set()
        tbls: set[str] = set()
        for k in p["routes"]:
            r = route_by_key.get(k)
            if r:
                svcs |= set(r["services"])
                tbls |= set(r["tables_direct"]) | set(r["tables_via_services"])
        return dict(
            app=p["app"], url=p["url"], label=p["label"], own=p.get("own_files", 0),
            direct=p.get("routes_direct", []), routes=p["routes"],
            services=sorted(svcs), tables=sorted(tbls),
        )  # fmt: skip

    c = data["counts"]
    slim = dict(
        meta=data["meta"],
        counts=dict(
            routes=c["routes"],
            tables=c["tables"],
            services=c["services"],
            pages=c["pages"],
            tasks=c["tasks"],
            beat=c["beat"],
            migrations=c["migrations"],
            head=data["meta"]["alembic_head"],
            connector=c["connector_routes"],
        ),  # fmt: skip
        modules=data["modules"],
        mod_edges=[
            [a, b, n] for (a, b), n in sorted(mod_edges.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
        pages=[page_row(p) for p in data["pages"]],
        routes=[
            dict(
                m=r["method"],
                p=r["path"],
                f=r["file"],
                mod=r["module"],
                s=r["services"],
                t=sorted(set(r["tables_direct"]) | set(r["tables_via_services"])),
                c=r["callers"],
            )
            for r in data["routes"]
        ],  # fmt: skip
        tables=[
            dict(
                t=_tname(t),
                mod=t["module"],
                model=t["model"],
                file=t["file"].split("juli_backend/")[-1],
                r=len(table_routes.get(_tname(t), ())),
                s=sorted(table_services.get(_tname(t), ())),
            )
            for t in data["tables"]
        ],  # fmt: skip
        services=[
            dict(
                n=s["service"],
                mod=s["module"],
                files=s["files"],
                t=len(s["tables"]),
                imp=sorted(s["imports"].items(), key=lambda kv: (-kv[1], kv[0]))[:6],
                inb=inbound.get(s["service"], 0),
            )
            for s in data["services"]
        ],  # fmt: skip
        tasks=data["tasks"],
        beat=data["beat"],
        stack=data["stack"],
        checks=data["checks"],
    )
    payload = json.dumps(slim, ensure_ascii=False, sort_keys=True).replace("</", "<\\/")
    tree = render_tree(data)
    page = (HERE / "template.html").read_text(encoding="utf-8")
    link = '<a href="#files">Files</a>' if tree else ""
    page = page.replace("<!--TREELINK-->", link).replace("<!--TREE-->", tree)
    return page.replace("/*DATA*/null", payload)


def main() -> None:
    root = HERE.parents[1]
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--in", dest="src", default=str(root / DEFAULT_IN))
    ap.add_argument("--out", default=str(root / DEFAULT_OUT))
    a = ap.parse_args()
    html = render(json.loads(Path(a.src).read_text(encoding="utf-8")))
    Path(a.out).write_text(html, encoding="utf-8")
    print(f"wrote {a.out} ({len(html) // 1024} KB)")


if __name__ == "__main__":
    main()
