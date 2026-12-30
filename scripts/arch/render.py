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


def _insert(root: dict, path: str, mod: str | None, issue: str | None = None) -> None:
    """Add a file; ``issue`` (red) says why it is not placed in its module's repo."""
    parts = path.split("/")
    node = root
    for d in parts[:-1]:
        node = node["dirs"].setdefault(d, _new_node())
    node["files"].append((parts[-1], mod, issue))


def _stats(node: dict) -> tuple[set[str], int, int]:
    """Placed modules under the node, red files (not placed), and total files (recursive)."""
    mods = {m for _, m, issue in node["files"] if m and not issue}
    red = sum(1 for _, _, issue in node["files"] if issue)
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
        tags = _tags(sorted(mods)) + (_tag(f"{red} not placed", "r") if red else "")
        out.append(
            f'<details class="{cls}"><summary><b>{escape(label)}/</b> '
            f'<span class="n">{total}</span> {tags}</summary>{_render_node(child)}</details>'
        )
    several = len({m for _, m, issue in node["files"] if m and not issue}) > 1
    if node["files"]:
        out.append('<ul class="files">')
        for name, mod, issue in sorted(node["files"], key=lambda f: (f[0], f[1] or "")):
            if issue:
                out.append(f'<li class="nomod">{escape(name)} {_tag(issue, "r")}</li>')
            elif several:
                out.append(f"<li>{escape(name)} {_tag(mod)}</li>")
            else:
                out.append(f"<li>{escape(name)}</li>")
        out.append("</ul>")
    return "".join(out)


def render_tree(data: dict) -> str:
    """Folder tree per target repo from ``file_modules``; "" when the JSON has none.

    A file with a module goes in that module's repo. A file that cannot be placed goes, red, in
    its natural folder when that folder exists under a repo tree, else in the unassigned group.
    Its red label says why: "no module" (no owning module), "<module>: module without repo"
    (the module has no repo) or "<module>: not in modules" (the module is not in ``modules``).
    """
    fm = data.get("file_modules")
    if not fm:
        return ""
    repo_of = {m["module"]: m.get("repo") for m in data["modules"]}
    repos = list(data["meta"]["repos"])
    trees: dict[str, dict] = defaultdict(_new_node)
    dirs_of: dict[str, set[str]] = defaultdict(set)
    orphans: list[tuple[str, str | None, str]] = []
    for path, mod in sorted(fm, key=lambda x: x[0]):
        repo = repo_of.get(mod) if mod else None
        if mod and repo:
            _insert(trees[repo], path, mod)
            parts = path.split("/")
            for i in range(1, len(parts)):
                dirs_of[repo].add("/".join(parts[:i]))
        elif not mod:
            orphans.append((path, None, "no module"))
        elif mod in repo_of:
            orphans.append((path, mod, f"{mod}: module without repo"))
        else:
            orphans.append((path, mod, f"{mod}: not in modules"))
    for path, mod, issue in orphans:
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
        _insert(trees[home], path, mod, issue)
    order = [r for r in repos if r in trees] + sorted(r for r in trees if r not in repos)
    order = [r for r in order if r != UNASSIGNED] + ([UNASSIGNED] if UNASSIGNED in trees else [])
    out = ['<h2 id="files">Files by repo and module</h2><div class="tree">']
    for r in order:
        mods, red, total = _stats(trees[r])
        cls = "repo bad-dir" if red else "repo"
        tags = _tags(sorted(mods)) + (_tag(f"{red} not placed", "r") if red else "")
        out.append(
            f'<details class="{cls}" data-repo="{escape(r)}" open><summary><b>{escape(r)}</b> '
            f'<span class="n">{total} files</span> {tags}</summary>'
            f"{_render_node(trees[r])}</details>"
        )
    out.append("</div>")
    return "".join(out)


# ---------------------------------------------------------------- job timeline (ETL-V4)
TL_LABEL, TL_AXIS, TL_ROW = 250, 960, 22


def _tl_x(hhmm: str) -> float:
    h, m = hhmm.split(":")
    return TL_LABEL + (int(h) * 60 + int(m)) / 1440 * TL_AXIS


def render_timeline(data: dict) -> str:
    """The beat schedule on a 24 h VN-time axis (UTC+7), one row per entry, with the tables each
    job reads and writes; a job in ``checks.read_before_write`` is red. "" without beat times."""
    beat = [b for b in data.get("beat", []) if "first_vn" in b]
    if not beat:
        return ""
    pairs = data.get("checks", {}).get("read_before_write", [])
    red = [r for r in pairs if not r.get("waived")]
    waived = [r for r in pairs if r.get("waived")]
    stale = data.get("checks", {}).get("stale_waivers", [])
    red_readers = {r["reader"] for r in red}
    rows = sorted(beat, key=lambda b: (b["first_vn"] or "99", b["entry"]))
    height = 34 + TL_ROW * len(rows)
    svg = [
        f'<svg id="timeline" viewBox="0 0 {TL_LABEL + TL_AXIS + 10} {height}" role="img" '
        'aria-label="Scheduled jobs on a 24 hour Vietnam-time axis">'
    ]
    for h in range(0, 25, 3):
        x = TL_LABEL + h / 24 * TL_AXIS
        svg.append(
            f'<line x1="{x:.1f}" y1="18" x2="{x:.1f}" y2="{height}" stroke="currentColor" '
            f'stroke-opacity=".15"/><text x="{x:.1f}" y="12" font-size="11" text-anchor="middle" '
            f'fill="currentColor">{h:02d}:00</text>'
        )
    for i, b in enumerate(rows):
        y = 26 + i * TL_ROW
        is_red = b["entry"] in red_readers
        color = "#ff4f00" if is_red else "currentColor"
        weight = ' font-weight="600"' if is_red else ""
        tip = escape(
            f"{b['entry']} ({b['task']}): reads {', '.join(b.get('reads', [])) or 'none found'};"
            f" writes {', '.join(b.get('writes', [])) or 'none found'}"
        )
        svg.append(
            f'<g class="tl{" tl-red" if is_red else ""}"><title>{tip}</title>'
            f'<text x="{TL_LABEL - 8}" y="{y + 12}" font-size="12" text-anchor="end" '
            f'fill="{color}"{weight}>{escape(b["entry"])}</text>'
        )
        if b["runs_per_day"] is None:
            svg.append(
                f'<text x="{TL_LABEL + 4}" y="{y + 12}" font-size="11" fill="currentColor" '
                f'opacity=".6">not a daily crontab: {escape(b["schedule"])}</text>'
            )
        elif not b["vn_times"]:
            svg.append(
                f'<rect x="{TL_LABEL}" y="{y + 4}" width="{TL_AXIS}" height="10" '
                f'fill="{color}" fill-opacity=".18"/><text x="{TL_LABEL + 6}" y="{y + 13}" '
                f'font-size="10.5" fill="currentColor">{b["runs_per_day"]} runs a day</text>'
            )
        else:
            for t in b["vn_times"]:
                svg.append(
                    f'<rect x="{_tl_x(t) - 1.5:.1f}" y="{y + 2}" width="3" height="14" '
                    f'fill="{color}"/>'
                )
            if len(b["vn_times"]) <= 4:
                last = b["vn_times"][-1]
                svg.append(
                    f'<text x="{_tl_x(last) + 5:.1f}" y="{y + 13}" font-size="10.5" '
                    f'fill="{color}">{" ".join(b["vn_times"])}</text>'
                )
        svg.append("</g>")
    svg.append("</svg>")
    out = [
        '<h3 id="timeline-h">Job timeline (Vietnam time, UTC+7)</h3>',
        '<p class="note">One row per beat entry, drawn from its crontab (UTC) shifted to '
        "Vietnam time; the day starts at 00:00 VN. Hover a row for the tables the job reads and "
        "writes (its task function and what it calls, found by static search). A red row reads "
        "a table before the job that writes it has run that day: every run of the reader comes "
        "before the writer's first run.</p>",
        '<figure><div class="scroll">' + "".join(svg) + "</div></figure>",
    ]
    if red:
        groups: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
        for r in red:
            groups[(r["reader_vn"], r["reader"], r["writer_vn"], r["writer"])].append(r["table"])
        out.append(
            f'<p class="bad">{len(red)} read-before-write orders ({len(groups)} job pairs)</p>'
            '<div class="tw"><table><thead><tr><th>Reader (last run, VN)</th>'
            "<th>Writer (first run, VN)</th><th>Tables</th></tr></thead><tbody>"
        )
        for (rvn, rd, wvn, wr), tables in sorted(groups.items()):
            out.append(
                f"<tr><td><b>{escape(rd)}</b> {rvn}</td><td>{escape(wr)} {wvn}</td>"
                f"<td>{''.join(_tag(t) for t in sorted(tables))}</td></tr>"
            )
        out.append("</tbody></table></div>")
    if stale:
        out.append(f'<p class="bad">{len(stale)} stale waivers (they match no pair)</p><ul>')
        for w in stale:
            out.append(
                f"<li><b>{escape(w['reader'])}</b> / {escape(w['writer'])} / "
                f"{_tag(w['table'])}: {escape(w['reason'])}</li>"
            )
        out.append("</ul>")
    if waived:
        out.append(
            f"<details><summary>{len(waived)} waived read-before-write orders "
            "(architecture.toml, with the reason)</summary>"
            '<div class="tw"><table><thead><tr><th>Reader (last run, VN)</th>'
            "<th>Writer (first run, VN)</th><th>Table</th><th>Reason</th><th>Evidence</th>"
            "</tr></thead><tbody>"
        )
        for r in waived:
            out.append(
                f"<tr><td><b>{escape(r['reader'])}</b> {r['reader_vn']}</td>"
                f"<td>{escape(r['writer'])} {r['writer_vn']}</td><td>{_tag(r['table'])}</td>"
                f"<td>{escape(r['reason'])}</td><td>{escape(r['evidence'])}</td></tr>"
            )
        out.append("</tbody></table></div></details>")
    return "".join(out)


# ---------------------------------------------------------------- levels (ETL-V3)
def render_levels(data: dict) -> str:
    """Module levels and the upward imports, grouped by module pair; "" when no module has one."""
    mods = [m for m in data["modules"] if m.get("level")]
    if not mods:
        return ""
    ups = data.get("checks", {}).get("upward_imports", [])
    pairs: Counter = Counter(
        (u["importer_module"], u["importer_level"], u["imported_module"], u["imported_level"])
        for u in ups
    )
    by_level: dict[str, list[str]] = defaultdict(list)
    for m in mods:
        by_level[m["level"]].append(m["module"])
    out = [
        '<h2 id="levels">Levels and upward imports</h2>',
        '<p class="note">Each module has one code level in <code>architecture.toml</code> '
        "(X lowest, then L0 ingest, L1 facts, L1b inputs, L2 aggregates, L3 registry, "
        "L4 decisions, L5a plans, L5b execution, L6 surfaces); <code>level_paths</code> sets "
        "another level for some files of a module. An import is upward when the imported file "
        "sits at a higher level than the importing file. The list is the R2 baseline: reported, "
        "not failed.</p>",
        '<div class="tw"><table><thead><tr><th>Level</th><th>Modules</th></tr></thead><tbody>',
    ]
    order = data.get("meta", {}).get("levels") or sorted(by_level)
    for lv in order:
        if lv in by_level:
            out.append(f"<tr><td><b>{lv}</b></td><td>{_tags(sorted(by_level[lv]))}</td></tr>")
    out.append("</tbody></table></div>")
    out.append(
        f'<p class="bad" id="upward-count">{len(ups)} upward imports '
        f"({len(pairs)} module pairs)</p>"
        '<div class="tw"><table><thead><tr><th>Importer (level)</th><th>Imports (level)</th>'
        "<th>Imports</th></tr></thead><tbody>"
    )
    for (im, il, tm, tl), n in sorted(pairs.items(), key=lambda kv: (-kv[1], kv[0])):
        out.append(f"<tr><td>{escape(im)} ({il})</td><td>{escape(tm)} ({tl})</td><td>{n}</td></tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def _names(items: list[str]) -> str:
    return "".join(_tag(i) for i in items) or '<span class="note">none</span>'


PLATFORM_KINDS = (
    ("modules", "Modules"),
    ("services", "Services"),
    ("tables", "Tables"),
    ("tasks", "Tasks"),
    ("beat", "Beat entries"),
    ("routes", "Routes"),
)


def _cell(names: list[str], label: str = "") -> str:
    """One column cell: the count, the names collapsed (an empty cell says none)."""
    if not names:
        return '<span class="note">0</span>'
    body = "".join(_tag(n, "m") for n in names)
    return f"<details><summary>{len(names)}{label}</summary><p>{body}</p></details>"


def render_platform(data: dict) -> str:
    """Platform lens (D552): current and target in Shopee | shared and both | TikTok columns.

    "" when the JSON has no platform view. Tags come from architecture.toml and target.toml only.
    """
    pv = data.get("platform_view")
    if not pv:
        return ""
    head = (
        "<thead><tr><th>{first}</th><th>Shopee</th><th>Shared and both</th>"
        "<th>TikTok</th></tr></thead>"
    )
    cur = pv["current"]
    rows = []
    for key, label in PLATFORM_KINDS:
        k = cur[key]
        mid = _cell(
            sorted(k["both"] + k["shared"]), f" ({len(k['both'])} both)" if k["both"] else ""
        )
        rows.append(
            f"<tr><td>{label}</td><td>{_cell(k['shopee'])}</td><td>{mid}</td>"
            f"<td>{_cell(k['tiktok'])}</td></tr>"
        )
    tg: dict[str, list[dict]] = {p: [] for p in ("shopee", "tiktok", "both", "shared")}
    for m in pv["target"]:
        tg[m["platform"]].append(m)

    def tcell(items: list[dict], spec: bool) -> str:
        if not items:
            return '<span class="note">0</span>'
        if not spec:
            return _cell([i["module"] for i in items])
        return "".join(
            f"<div><code>{escape(i['module'])}</code> "
            f'<span class="note">{escape(i["spec"])}</span></div>'
            for i in items
        )

    mid_items = sorted(tg["both"] + tg["shared"], key=lambda i: i["module"])
    trow = (
        f"<tr><td>Target modules, adapters, executors</td><td>{tcell(tg['shopee'], True)}</td>"
        f"<td>{tcell(mid_items, False)}</td><td>{tcell(tg['tiktok'], True)}</td></tr>"
    )
    return (
        '<h2 id="platform">Platform lens: Shopee and TikTok</h2>'
        '<p class="note">A tag is read from the <code>platform</code> key of a module in '
        "<code>architecture.toml</code> (or <code>target.toml</code>) or from an adapter glob, "
        "never from a file or table name. A service or table takes the tag of the files that "
        "define or write it; a platform needs every one of those files tagged. One with some "
        'untagged files is shared and reads "touched by Shopee 1/6" (1 of its 6 files). A route, '
        "task or beat entry takes the tag of its file. Anything untagged is shared.</p>"
        "<h3>Current</h3>"
        f'<div class="tw"><table>{head.format(first="Kind")}<tbody>{"".join(rows)}</tbody>'
        "</table></div><h3>Target (spec v7 s6.5 Platforms)</h3>"
        f'<div class="tw"><table>{head.format(first="Kind")}<tbody>{trow}</tbody></table></div>'
    )


def render_target_diff(data: dict) -> str:
    """Target vs current (ETL-V5): counts and the four lists; "" without a target snapshot."""
    td = data.get("target_diff") or {}
    if not td.get("present"):
        return ""
    c = td["counts"]
    out = [
        '<h2 id="target-diff">Target vs current</h2>',
        '<p class="note">The target is <code>design/architecture/target.toml</code>, '
        "changed only by an approved spec. A current module meets it through the module map, "
        "a table by name. "
        "Missing: in the target, not in the code. Extra: in the code, not in the target (modules, "
        "tables no target writer owns, tables the target retires that still exist). Wrong level: a "
        "module whose level is none of the levels of its target modules. Extra writers: tables "
        "whose write sites sit in more than one package (or in a module the map does not send to "
        "the writer).</p>",
        '<div class="figs">'
        f'<div><b id="td-missing-count">{c["missing"]}</b><span>missing</span></div>'
        f'<div><b id="td-extra-count">{c["extra"]}</b><span>extra</span></div>'
        f'<div><b id="td-wrong-level-count">{c["wrong_level"]}</b><span>wrong level</span></div>'
        f'<div><b id="td-extra-writers-count">{c["extra_writers"]}</b><span>tables with extra '
        "writers</span></div>"
        f'<div><b id="td-pending-count">{c["pending"]}</b><span>pending (not diffed)</span></div>'
        "</div>",
        f"<h3>Missing ({c['missing']})</h3>",
        f"<p>Modules: {_names(td['missing']['modules'])}</p>",
        f"<p>Tables: {_names(td['missing']['tables'])}</p>",
        f"<h3>Extra ({c['extra']}, of which {td['unclassified_tables']} tables are not yet "
        "classified, below)</h3>",
        f"<p>Modules: {_names(td['extra']['modules'])}</p>",
        f"<p>Tables retired by the target that still exist: "
        f"{_names(td['extra']['retired_still_exist'])}</p>",
        f"<h3>Wrong level ({c['wrong_level']})</h3>",
    ]
    if td["wrong_level"]:
        out.append(
            '<div class="tw"><table><thead><tr><th>Module</th><th>Level now</th>'
            "<th>Target modules and levels</th></tr></thead><tbody>"
        )
        for w in td["wrong_level"]:
            tl = "".join(_tag(f"{k} {v}") for k, v in sorted(w["target_levels"].items()))
            out.append(
                f"<tr><td>{escape(w['module'])}</td><td>{escape(str(w['level']))}</td>"
                f"<td>{tl}</td></tr>"
            )
        out.append("</tbody></table></div>")
    else:
        out.append('<p class="note">none</p>')
    out.append(f"<h3>Extra writers ({c['extra_writers']} tables)</h3>")
    if td["extra_writers"]:
        out.append(
            '<div class="tw"><table><thead><tr><th>Table</th><th>Target writer</th>'
            "<th>Writer packages (module): write-site files</th></tr></thead><tbody>"
        )
        for e in td["extra_writers"]:
            ex = "".join(
                f"<div><b>{escape(x['package'])}</b> ({escape(x['module'])}): "
                + ", ".join(
                    f"<code>{escape(f.split('juli_backend/')[-1])}</code>" for f in x["files"]
                )
                + "</div>"
                for x in e["packages"]
            )
            out.append(
                f"<tr><td><code>{escape(e['table'])}</code></td>"
                f"<td>{escape(e['target_writer'])}</td><td>{ex}</td></tr>"
            )
        out.append("</tbody></table></div>")
    else:
        out.append('<p class="note">none</p>')
    out.append(
        f"<h3>Pending, not diffed ({c['pending']})</h3>"
        f"<p>{_names([p['name'] for p in td['pending']])}</p>"
        '<details id="td-unclassified"><summary>Not yet classified, waits for the R6 orphan list '
        f"({len(td['extra']['tables'])} tables no target writer owns)</summary>"
        f"<p>{_names(td['extra']['tables'])}</p></details>"
    )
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
        checks={
            k: v
            for k, v in data["checks"].items()
            if k not in ("upward_imports", "read_before_write")
        },
    )
    payload = json.dumps(slim, ensure_ascii=False, sort_keys=True).replace("</", "<\\/")
    tree = render_tree(data)
    levels = render_levels(data)
    tdiff = render_target_diff(data)
    plat = render_platform(data)
    page = (HERE / "template.html").read_text(encoding="utf-8")
    link = '<a href="#files">Files</a>' if tree else ""
    link += '<a href="#levels">Levels</a>' if levels else ""
    link += '<a href="#platform">Platform lens</a>' if plat else ""
    link += '<a href="#target-diff">Target vs current</a>' if tdiff else ""
    page = page.replace("<!--TREELINK-->", link).replace("<!--TREE-->", tree)
    page = page.replace("<!--LEVELS-->", levels).replace("<!--TIMELINE-->", render_timeline(data))
    page = page.replace("<!--PLATFORM-->", plat).replace("<!--TARGETDIFF-->", tdiff)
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
