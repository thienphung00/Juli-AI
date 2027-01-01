"""#842 — the main domain serves Landing; the dashboard is retired from production.

Pins each acceptance criterion that is verifiable from the repo. The runtime half
(sign-in round trip, public serving) is verified live at rollout.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
VHOST = REPO_ROOT / "infra" / "nginx" / "app-juli.com.conf"
DEPLOY = REPO_ROOT / "infra" / "scripts" / "deploy.sh"
FASTTRACK_WORKFLOWS = tuple(
    REPO_ROOT / ".github" / "workflows" / name
    for name in ("fasttrack-pr.yml", "fasttrack-gate.yml", "fasttrack-deploy.yml")
)
UPTIME = REPO_ROOT / ".github" / "workflows" / "uptime.yml"


def test_main_domain_upstream_is_landing() -> None:
    conf = VHOST.read_text(encoding="utf-8")
    # #843 moved the upstream into a deployment-owned include; the seed names :3007.
    assert "include /etc/nginx/juli/landing-upstream.conf;" in conf
    assert "proxy_pass http://juli_landing;" in conf
    assert "127.0.0.1:3000" not in conf, "the retired dashboard must not be routed"
    seed = (REPO_ROOT / "infra" / "nginx" / "landing-upstream.conf").read_text(encoding="utf-8")
    assert "server 127.0.0.1:3007;" in seed


def test_no_new_tls_or_server_names_were_needed() -> None:
    """AC: no new DNS record or TLS certificate — the existing cert and names hold."""
    conf = VHOST.read_text(encoding="utf-8")
    assert "/etc/letsencrypt/live/app-juli.com/fullchain.pem" in conf
    assert "server_name app-juli.com www.app-juli.com;" in conf


def test_dashboard_is_never_deployed() -> None:
    source = "\n".join(
        line
        for line in DEPLOY.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )
    assert "systemctl restart juli-web" not in source
    assert "build-frontend-review" not in source
    assert "apps/dashboard" not in source


def test_dashboard_is_deleted_and_not_in_ci() -> None:
    """#842 kept the retired dashboard under CI; fast-track P53 (C1) deleted it.

    Neither the app nor a CI job for it may come back.
    """
    assert not (REPO_ROOT / "apps" / "dashboard").exists()
    for path in FASTTRACK_WORKFLOWS:
        assert path.is_file(), f"{path.name} is missing; this guard has lost its subject"
        assert "apps/dashboard" not in path.read_text(encoding="utf-8"), path.name


def test_uptime_monitoring_covers_landing_once_live() -> None:
    """AC: uptime covers the landing page. uptime.yml polls the main domain, so
    coverage transfers to Landing at the instant of cutover with no change."""
    workflow = UPTIME.read_text(encoding="utf-8")
    assert "https://app-juli.com/" in workflow
