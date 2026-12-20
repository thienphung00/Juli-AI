"""ETL-V1: the architecture page shows a folder tree per target repo, tagged by module."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _render_mod():
    spec = importlib.util.spec_from_file_location("arch_render", REPO / "scripts/arch/render.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fixture(with_tree: bool = True) -> dict:
    d = {
        "meta": {"alembic_head": "001", "repos": ["juli-backend", "juli-web", "archive"]},
        "counts": dict(routes=0, tables=0, services=0, pages=0, tasks=0, beat=0, migrations=0,
                       connector_routes=0),  # fmt: skip
        "modules": [
            {
                "module": "cards",
                "repo": "juli-backend",
                "files": 2,
                "layer": "feature",
                "description": "",
            },
            {
                "module": "chat",
                "repo": "juli-backend",
                "files": 1,
                "layer": "feature",
                "description": "",
            },
            {
                "module": "demo",
                "repo": "juli-web",
                "files": 1,
                "layer": "feature",
                "description": "",
            },
        ],
        "services": [], "service_edges": [], "routes": [], "tables": [], "pages": [],
        "tasks": [], "beat": [], "stack": {}, "migrations": [],
        "checks": {"backend_files_without_module": ["backend/src/x/orphan.py"]},
    }  # fmt: skip
    if with_tree:
        d["file_modules"] = [
            ["backend/src/x/a.py", "cards"],
            ["backend/src/x/b.py", "chat"],
            ["backend/src/y/c.py", "cards"],
            ["backend/src/x/orphan.py", None],
            ["tools/stray.py", None],
            ["web/demo/page.tsx", "demo"],
        ]
    return d


def test_tree_groups_by_repo_and_tags_folders_with_modules():
    html = _render_mod().render(_fixture())
    assert 'data-repo="juli-backend"' in html and 'data-repo="juli-web"' in html
    assert html.index('data-repo="juli-backend"') < html.index('data-repo="juli-web"')
    # folder backend/src/x spans two modules: both tags on the folder, and per-file tags
    x = re.search(r"<details class=\"dir[^\"]*\"><summary><b>x/</b>.*?</summary>", html).group(0)
    assert ">cards<" in x and ">chat<" in x
    # folder y holds one module: tag on the folder, none on its file line
    y = re.search(r"<b>y/</b>.*?</details>", html).group(0)
    assert ">cards<" in y and "<li>c.py</li>" in y


def test_file_without_module_is_red_in_natural_folder_or_unassigned():
    html = _render_mod().render(_fixture())
    assert '<li class="nomod">orphan.py' in html
    # orphan.py sits in the existing backend/src/x folder, so it is inside the juli-backend tree
    backend = html.split('data-repo="juli-backend"')[1].split('data-repo="juli-web"')[0]
    assert "orphan.py" in backend and "stray.py" not in backend
    # tools/ exists under no repo tree: red unassigned group
    un = html.split('data-repo="unassigned"')[1]
    assert '<li class="nomod">stray.py' in un
    assert "bad-dir" in backend  # red marker on the ancestor folders


def test_deterministic_and_self_contained():
    r = _render_mod()
    a, b = r.render(_fixture()), r.render(_fixture())
    assert a == b
    tree = a[a.index('<h2 id="files">') : a.index('<h2 id="modules">')]
    assert "http" not in tree


def test_no_file_modules_renders_without_tree_section():
    html = _render_mod().render(_fixture(with_tree=False))
    assert 'id="files"' not in html and "<!--TREE" not in html
    assert '<h2 id="modules">' in html


def test_file_whose_module_has_no_repo_or_is_unknown_is_labelled_by_its_module():
    """GAP-arch-tree-repo-none: such a file is no longer called "no module"."""
    data = _fixture()
    data["modules"].append(
        {"module": "norepo", "repo": None, "files": 1, "layer": "", "description": ""}
    )
    data["file_modules"] += [["backend/src/x/lost.py", "norepo"], ["tools/ghost.py", "gone"]]
    html = _render_mod().render(data)
    assert (
        '<li class="nomod">lost.py <span class="tag r">norepo: module without repo</span>' in html
    )
    assert '<li class="nomod">ghost.py <span class="tag r">gone: not in modules</span>' in html
    assert '<li class="nomod">orphan.py <span class="tag r">no module</span>' in html
