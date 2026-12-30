"""Contract tests for the Phase 2.6 Demo workspace foundation."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_PACKAGES = (
    ROOT / "apps" / "demo",
    ROOT / "packages" / "theme",
    ROOT / "packages" / "ui",
    ROOT / "packages" / "utils",
)
SOURCE_EXTENSIONS = {".js", ".jsx", ".mjs", ".ts", ".tsx"}


def _package_json(path: Path) -> dict[str, object]:
    return json.loads((path / "package.json").read_text(encoding="utf-8"))


_VALUE_IMPORT = re.compile(r'^\s*import\s+(?!type\b)[^;]*?from "(\.\.?/[^"]+)"', re.M | re.S)


def _home_surface() -> str:
    """The home surface's source: `app/page.tsx` plus the local components it renders.

    These assertions used to read `app/page.tsx` alone. W6 extracted the markup
    into `components/demo-landing.tsx` (#1319's dual entry), leaving the page a
    four-line shell — so every content assertion below started failing against a
    refactor that changed nothing a user can see. The contract is about what the
    home surface *contains*, not which file holds it, so it follows the imports
    one level rather than pinning a path a component extraction is free to move.
    """
    page = ROOT / "apps" / "demo" / "src" / "app" / "page.tsx"
    seen: set[Path] = set()
    parts: list[str] = []

    def walk(path: Path) -> None:
        # Transitive, because the extraction is several levels deep: page.tsx
        # renders HomePageClient → DemoLanding → SampleHome → HomeOverview, which
        # holds the matrix and the Vietnamese copy (AC-8.5). Following one level
        # would still miss it.
        resolved = path.resolve()
        if resolved in seen or not resolved.is_file():
            return
        seen.add(resolved)
        text = resolved.read_text(encoding="utf-8")
        parts.append(text)
        # value imports only: an `import type` is erased at build time and renders nothing
        # (batch 8's prefetch reaches the Quyết định client, whose types name card fields)
        for rel in _VALUE_IMPORT.findall(text):
            for suffix in (".tsx", ".ts"):
                walk(resolved.parent / (rel + suffix))

    walk(page)
    return "\n".join(parts)


def _source_files(path: Path) -> list[Path]:
    return [
        candidate
        for candidate in path.rglob("*")
        if candidate.is_file()
        and candidate.suffix in SOURCE_EXTENSIONS
        and "node_modules" not in candidate.parts
        and ".next" not in candidate.parts
        and "e2e" not in candidate.parts
        and candidate.name != "playwright.config.ts"
    ]


def _declared_dependencies(package: dict[str, object]) -> set[str]:
    dependencies: set[str] = set()
    for field in ("dependencies", "devDependencies", "peerDependencies"):
        values = package.get(field)
        if isinstance(values, dict):
            dependencies.update(str(name) for name in values)
    return dependencies


def _contains_cycle(graph: dict[str, set[str]]) -> bool:
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        if any(visit(neighbor) for neighbor in graph[node]):
            return True
        visiting.remove(node)
        visited.add(node)
        return False

    return any(visit(node) for node in graph)


def test_root_declares_real_pnpm_turbo_workspace() -> None:
    root_package = _package_json(ROOT)

    assert str(root_package["packageManager"]).startswith("pnpm@10.")
    workspace = yaml.safe_load((ROOT / "pnpm-workspace.yaml").read_text(encoding="utf-8"))
    # apps/landing joined in Phase 2.7 (#785 shipped the app; it was wired into
    # the workspace afterwards). apps/connector (the Juli Connector extension,
    # fast track P24 / D31.4) joined after it. The old npm-owned apps/dashboard
    # was deleted in fast-track P53 (C1); it must not come back via `apps/*`.
    assert set(workspace["packages"]) == {
        "apps/demo",
        "apps/landing",
        "apps/connector",
        "packages/*",
    }
    assert not (ROOT / "apps" / "dashboard").exists()
    lock = yaml.safe_load((ROOT / "pnpm-lock.yaml").read_text(encoding="utf-8"))
    assert "apps/dashboard" not in lock["importers"]
    assert (ROOT / "turbo.json").is_file()
    assert {"lint", "type-check", "test", "build"} <= set(
        root_package["scripts"]  # type: ignore[arg-type]
    )


def test_demo_and_shared_packages_expose_documented_public_surfaces() -> None:
    for package_path in WORKSPACE_PACKAGES:
        package = _package_json(package_path)
        assert package["private"] is True
        assert (package_path / "MODULE.md").is_file()

    demo = _package_json(ROOT / "apps" / "demo")
    assert {"lint", "type-check", "test", "build"} <= set(
        demo["scripts"]  # type: ignore[arg-type]
    )


def test_demo_is_private_app_router_typescript_tailwind_app() -> None:
    demo_root = ROOT / "apps" / "demo"
    demo = _package_json(demo_root)
    globals_css = (demo_root / "src/app/globals.css").read_text(encoding="utf-8")

    assert demo["private"] is True
    assert "next" in demo["dependencies"]  # type: ignore[operator]
    assert (demo_root / "src/app/layout.tsx").is_file()
    assert (demo_root / "src/app/page.tsx").is_file()
    assert (demo_root / "tsconfig.json").is_file()
    assert '@import "tailwindcss";' in globals_css


def test_one_rail_and_a_safe_home_overview() -> None:
    """One rail for TikTok Shop and Shopee (owner, 2026-11-19): Tổng quan / Phân tích /
    Quyết định / Dữ liệu shop, with Cài đặt in the shop-avatar menu (ADR-109 decision 7);
    decision 3 replaced the two Home launchers with the report overview (GMV / Đơn / AOV +
    the 5-stream matrix). What stays contractual: the TikTok routes, Juli is the fourth rail entry
    (`/juli`, shown only where the shop has the tab enabled), and Home offers no
    approve/reject or settings control."""
    demo_root = ROOT / "apps" / "demo" / "src"
    nav = (demo_root / "lib/app-navigation.ts").read_text(encoding="utf-8")
    home = _home_surface()

    for route in ('"/"', '"/decisions"', '"/analytics"', '"/settings"'):
        assert route in nav
    assert 'key: "juli", label: "Juli", href: { tiktok: "/juli", shopee: "/juli" }' in nav
    assert nav.index('key: "juli"') > nav.index('key: "decisions"')
    order = [nav.index(f'label: "{label}"') for label in ("Tổng quan", "Phân tích")]
    assert order == sorted(order) and "ACTIONS_DESTINATION_LABEL, href" in nav
    assert "StreamMatrix" in home and "buildHomeOverview" in home
    assert not re.search(r"Phê duyệt|Từ chối|Mẫu quy trình|Ngưỡng|ROAS|CSAT", home)


def test_theme_and_shared_home_primitives_are_consumed_by_demo() -> None:
    demo_root = ROOT / "apps" / "demo" / "src"
    globals_css = (demo_root / "app/globals.css").read_text(encoding="utf-8")
    home = _home_surface()

    assert '@import "@juli/theme/tokens.css";' in globals_css
    assert '@import "@juli/ui/styles.css";' in globals_css
    # The shared primitives are consumed by the app's working surfaces
    # (Quyết định, Cài đặt, recommendation panels). D44.5 (P34-F) moved the
    # signed-out entry to its own auth screen with ink buttons, so the home
    # surface itself no longer has to import `@juli/ui`.
    consumers = [
        path
        for path in _source_files(demo_root)
        if "__tests__" not in path.parts and 'from "@juli/ui"' in path.read_text(encoding="utf-8")
    ]
    assert consumers, "apps/demo no longer consumes @juli/ui anywhere"
    # AC-8.5: Home's figures come from the ADR-108 report and are formatted
    # by `lib/vn-format.ts`, which mirrors the report page's own formatters
    # (backend `shop_diagnosis/render.py`) — not `@juli/utils`, whose mock-era
    # formatters no longer reach Home.
    assert 'from "../../lib/vn-format"' in home


def test_shared_formatters_and_mock_fixtures_run_without_network() -> None:
    root_scripts = _package_json(ROOT)["scripts"]
    home_test = (ROOT / "apps/demo/src/__tests__/home.test.tsx").read_text(encoding="utf-8")

    assert "pnpm --filter @juli/utils test" in root_scripts["check:demo"]  # type: ignore[index]
    assert (ROOT / "packages/utils/src/index.test.ts").is_file()
    assert "expect(fetchSpy).not.toHaveBeenCalled()" in home_test


def test_demo_ci_independently_installs_lints_typechecks_tests_and_builds() -> None:
    workflows = ROOT / ".github/workflows"
    gate = yaml.safe_load((workflows / "fasttrack-gate.yml").read_text(encoding="utf-8"))
    deploy = yaml.safe_load((workflows / "fasttrack-deploy.yml").read_text(encoding="utf-8"))
    gate_runs = "\n".join(str(s.get("run", "")) for s in gate["jobs"]["frontend"]["steps"])
    deploy_runs = "\n".join(str(s.get("run", "")) for s in deploy["jobs"]["build"]["steps"])
    root_scripts = _package_json(ROOT)["scripts"]

    assert "pnpm install --frozen-lockfile" in gate_runs
    assert "pnpm lint:demo && pnpm type-check:demo && pnpm test:demo" in gate_runs
    assert "build-release-artifact.sh --app demo" in deploy_runs
    check_demo = root_scripts["check:demo"]  # type: ignore[index]
    for task in ("lint:demo", "type-check:demo", "test:demo", "build:demo"):
        assert task in check_demo


def test_home_responsive_focus_touch_vietnamese_and_reduced_motion_contract() -> None:
    globals_css = (ROOT / "apps/demo/src/app/globals.css").read_text(encoding="utf-8")
    ui_css = (ROOT / "packages/ui/styles.css").read_text(encoding="utf-8")
    tokens_css = (ROOT / "packages/theme/tokens.css").read_text(encoding="utf-8")
    home = _home_surface()
    nav = (ROOT / "apps/demo/src/lib/app-navigation.ts").read_text(encoding="utf-8")
    destination_copy = (ROOT / "apps/demo/src/lib/destination-copy.ts").read_text(encoding="utf-8")

    assert "@media (min-width: 42rem)" in globals_css
    assert "@media (min-width: 56rem)" in globals_css
    assert ":focus-visible" in globals_css
    assert ":focus-visible" in ui_css
    assert "--juli-touch-target: 44px" in tokens_css
    assert "@media (prefers-reduced-motion: reduce)" in globals_css
    assert "Lượt hiển thị/ngày" in home
    assert "Quyết định" in destination_copy and "Phân tích" in nav


def test_workspace_import_boundaries_are_acyclic_and_app_isolated() -> None:
    import_pattern = re.compile(r"""(?:from\s+|import\s*\(|require\s*\()\s*["'](?P<path>[^"']+)""")
    app_paths = {
        str(_package_json(path)["name"]): path.resolve()
        for path in ROOT.glob("apps/*")
        if (path / "package.json").is_file()
    }
    package_paths = {
        str(_package_json(path)["name"]): path.resolve()
        for path in ROOT.glob("packages/*")
        if (path / "package.json").is_file()
    }

    package_graph: dict[str, set[str]] = {}
    for package_name, package_path in package_paths.items():
        dependencies = _declared_dependencies(_package_json(package_path))
        assert dependencies.isdisjoint(app_paths), (
            f"{package_path.relative_to(ROOT)}/package.json depends on an app"
        )
        package_graph[package_name] = dependencies.intersection(package_paths)
        for source_file in _source_files(package_path):
            imports = import_pattern.findall(source_file.read_text(encoding="utf-8"))
            for value in imports:
                relative_target = (
                    (source_file.parent / value).resolve() if value.startswith(".") else None
                )
                assert value not in app_paths and not any(
                    relative_target is not None and relative_target.is_relative_to(app_path)
                    for app_path in app_paths.values()
                ), f"{source_file.relative_to(ROOT)} imports an app"

    assert not _contains_cycle(package_graph), "shared package dependency cycle detected"

    for app_name, app_path in app_paths.items():
        sibling_paths = {name: path for name, path in app_paths.items() if name != app_name}
        for source_file in _source_files(app_path):
            imports = import_pattern.findall(source_file.read_text(encoding="utf-8"))
            for value in imports:
                relative_target = (
                    (source_file.parent / value).resolve() if value.startswith(".") else None
                )
                assert value not in sibling_paths and not any(
                    relative_target is not None and relative_target.is_relative_to(sibling_path)
                    for sibling_path in sibling_paths.values()
                ), f"{source_file.relative_to(ROOT)} imports a sibling app"


# The two environment variables the demo is allowed to read, and nothing else.
# Both are `NEXT_PUBLIC_*`, which Next.js compiles into the client bundle — they
# are public by construction, and the anon key is designed to be published and is
# constrained by RLS rather than by secrecy.
# P91 integration: the plan and KOL screens are on by default; these two public build-time
# switches (value "0" turns the screen off) are the one deliberate addition. They hold no secret.
# P92 integration: NEXT_PUBLIC_P92_BUILDER is the same kind of switch ("0" = the P91 builder).
_ALLOWED_DEMO_ENV = frozenset(
    {
        "NEXT_PUBLIC_SUPABASE_URL",
        "NEXT_PUBLIC_SUPABASE_ANON_KEY",
        "NEXT_PUBLIC_P91_PLAN",
        "NEXT_PUBLIC_P91_KOL",
        "NEXT_PUBLIC_P92_BUILDER",
    }
)

# Word-bound env-style prefixes only — product ids like GMV_TIKTOK_* must not match.
_FORBIDDEN_IN_DEMO = re.compile(
    r"(NEXT_PUBLIC_API_URL|DATABASE_URL|\bTIKTOK_|SUPABASE_SERVICE|SERVICE_ROLE)"
)
_ENV_READ = re.compile(r"process\.env\.([A-Z0-9_]+)")


def test_demo_source_reads_only_the_two_public_supabase_variables() -> None:
    """NARROWED (#1321, ADR-094). This asserted that demo source touches
    `process.env` at all — the Phase 2.6 "no backend or authentication
    dependency" claim.

    That claim was retired by design: `Đăng nhập với Google` (#1319) is real
    Supabase Auth, and `lib/supabase-auth.ts` legitimately reads
    `NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_ANON_KEY`. `MODULE.md`
    records the retirement; this test did not follow, so it failed on the wave
    for a change that was intended.

    Deleting it would give up a real control, so it is narrowed instead — and
    narrowed to be STRICTER in the part that still matters. It no longer bans
    `process.env` wholesale; it enumerates exactly which two variables may be
    read, so a third one added later fails here rather than passing unnoticed.
    A service-role key or a `DATABASE_URL` in demo source is still caught.
    """
    sources = _source_files(ROOT / "apps" / "demo")
    assert sources

    for source_file in sources:
        content = source_file.read_text(encoding="utf-8")
        where = source_file.relative_to(ROOT)
        assert not _FORBIDDEN_IN_DEMO.search(content), f"secret-shaped reference in {where}"
        for name in set(_ENV_READ.findall(content)):
            assert name in _ALLOWED_DEMO_ENV, (
                f"{where} reads process.env.{name}; the demo may read only "
                f"{sorted(_ALLOWED_DEMO_ENV)}. Adding another environment "
                f"dependency to the demo surface is a decision, not an edit."
            )
