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
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_IN = "docs/architecture/generated/architecture.json"
DEFAULT_OUT = "docs/architecture/generated/index.html"


def _tname(t: dict) -> str:
    return (t["schema"] + "." if t["schema"] != "public" else "") + t["table"]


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
    return (HERE / "template.html").read_text(encoding="utf-8").replace("/*DATA*/null", payload)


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
