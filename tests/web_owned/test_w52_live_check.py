"""W52 T3/T4/T6 (owner D359/D360): the automatic live check after a deploy.

- live_check.py --summary-only: stdout is ONE counts line (public Actions log), the table goes to
  --out, text baseline lines turn a mismatch PRE-EXISTING, --api-json feeds the screen walk;
- infra/scripts/live-check-vps.sh prints exactly one line per run, whatever the tool prints;
- state.py live-result (auto `done` / critical item), live-waive, live-gate; run_live_jobs reads
  the jobs + log lines; deploy_watch.py retries transient GitHub errors;
- fasttrack-deploy.yml has the live-check and screen-walk jobs over the deploy's SSH action;
- the screen walk's selectors exist in the demo source.
Fixture rows, fake GitHub and temp git repos only: no network, no database, no shop data."""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import types
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, quote_plus

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
BIN = REPO / "fasttrack" / "bin"
TAG = "fasttrack-deploy-20261208T1200Z"
SHOP_ID = "0f0e0d0c-0b0a-4000-8000-0000000000aa"  # fabricated, not a real shop


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


live = _load("live_check", BIN / "live_check.py")
state = _load("w52_state", REPO / "fasttrack" / "state.py")
dw = _load("deploy_watch", BIN / "deploy_watch.py")


# ---------------------------------------------------------------------------- live_check.py
def _results() -> list[Any]:
    """Shop 1: one new GMV mismatch, two unverifiable ladder margins; shop 2: one baselined ads."""
    win = live.Window(dt.date(2026, 12, 1), dt.date(2026, 12, 7))
    ref = live.reference_from_rows(
        {"gmv": 123456789, "orders": 4321, "days": 7},
        {
            "ads_spend": 9876543,
            "profit": 2345678,
            "buyer_paid_known": 100000000,
            "known_cost_gmv": 120000000,
            "key_days": 7,
            "days": 7,
            "profit_days": 7,
            "line_days": 7,
        },
        win,
    )
    api = {
        "gmv": Decimal(123999999),
        "orders": Decimal(4321),
        "aov": Decimal(123456789) / Decimal(4321),
        "ads": Decimal(9876543),
        "profit": Decimal(2345678),
        "margin_gross": None,
        "margin_contribution": None,
        "margin": Decimal(2345678) / Decimal(100000000) * 100,
    }
    one = live.ShopResult("shop 1 (shopee)", live.compare(api, ref))
    api2 = {**api, "gmv": Decimal(123456789), "ads": Decimal(1)}
    two = live.ShopResult("shop 2 (shopee)", live.compare(api2, ref))
    return [one, two]


def test_counts_line_carries_only_counts_and_the_tag() -> None:
    res = _results()
    line = live.summary_line(TAG, res)
    n = live.counts(res)
    assert n == {
        "shops": 2,
        "metrics": 16,
        "new": 2,
        "pre_existing": 0,
        "unverifiable": 4,
        "stale": 0,
        "real": 0,
    }
    assert line == (
        f"LIVE_CHECK tag={TAG} shops=2 metrics=16 new=2 pre_existing=0 unverifiable=4 stale=0"
    )
    with pytest.raises(ValueError, match="tag must be"):
        live.summary_line("bad tag; rm -rf", res)


def test_summary_only_stdout_has_no_digits_but_the_counts_and_no_shop_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fake_collect(args: Any, win: Any, http: bool, token: str, *rest: Any) -> list[Any]:
        return _results()

    monkeypatch.setattr(live, "collect", fake_collect)
    out = tmp_path / "live-checks" / f"{TAG}.txt"
    apij = tmp_path / "live-checks" / TAG / "api.json"
    base = tmp_path / "live-checks" / "baseline.txt"
    base.parent.mkdir(parents=True)
    # shop 2's ads mismatch is accepted (copied from an earlier report's baseline lines)
    ads_cause = next(c.cause for c in _results()[1].checks if c.metric == "ads")
    base.write_text(
        f"# accepted 2026-12-08\n{live.baseline_line('shop 2 (shopee)', 'ads', ads_cause)}\n"
    )
    rc = live.main(
        [
            "--shop",
            SHOP_ID,
            "--shop",
            SHOP_ID.replace("aa", "bb"),
            "--end",
            "2026-12-07",
            "--summary-only",
            "--tag",
            TAG,
            "--out",
            str(out),
            "--api-json",
            str(apij),
            "--baseline",
            str(base),
        ]
    )
    stdout = capsys.readouterr().out
    assert rc == 1  # a new mismatch remains on shop 1
    lines = stdout.splitlines()
    assert len(lines) == 1
    m = re.fullmatch(
        rf"LIVE_CHECK tag={re.escape(TAG)} shops=(\d+) metrics=(\d+) new=(\d+) "
        r"pre_existing=(\d+) unverifiable=(\d+) stale=(\d+)",
        lines[0],
    )
    assert m is not None
    assert [int(x) for x in m.groups()] == [2, 16, 1, 1, 4, 0]
    rest = lines[0].replace(f"tag={TAG}", "")
    assert re.findall(r"\d+", rest) == ["2", "16", "1", "1", "4", "0"]
    assert SHOP_ID not in stdout and "shop 1" not in stdout and "2026-12" not in stdout
    # the table and the copy-ready baseline lines are in --out only
    table = out.read_text()
    assert "123,999,999" in table and "PRE-EXISTING" in table
    assert live.BASELINE_HEADER in table
    assert "shop 1 (shopee) | gmv | " in table
    data = json.loads(apij.read_text())
    assert data["window"] == {"start": "2026-12-01", "end": "2026-12-07"}
    assert data["shops"][0]["label"] == "shop 1 (shopee)"
    assert data["shops"][0]["values"]["gmv"] == "123999999"
    assert data["shops"][0]["values"]["margin_gross"] is None


def test_summary_only_needs_out(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        live.main(["--shop", SHOP_ID, "--summary-only", "--tag", TAG])
    assert exc.value.code == 2
    assert "--summary-only needs --out" in capsys.readouterr().err


def test_text_baseline_lines_and_json_both_read(tmp_path: Path) -> None:
    txt = "# comment\n\nshop 1 (shopee) | gmv | source: x | with a bar\n"
    assert live.parse_baseline_text(txt) == [
        {"shop": "shop 1 (shopee)", "metric": "gmv", "cause": "source: x | with a bar"}
    ]
    js = json.dumps([{"shop": "shop 1 (shopee)", "metric": "ads", "cause": "c"}])
    assert live.parse_baseline_text(js)[0]["metric"] == "ads"
    with pytest.raises(ValueError, match="baseline line"):
        live.parse_baseline_text("just one field\n")
    assert live.read_baseline(tmp_path / "missing.txt") == []


# ---------------------------------------------------------------------------- D364 discovery
#: fabricated shops (not real): id, kind, platform, is_active, name; orders > 0 means data
FAKE_SHOPS = [
    ("0f0e0d0c-0b0a-4000-8000-0000000000c1", "real", "shopee", True, "Fake Real Shop C", 5),
    ("0f0e0d0c-0b0a-4000-8000-0000000000c2", "real", "tiktok", True, "Fake Real Shop D", 0),
    ("0f0e0d0c-0b0a-4000-8000-0000000000c3", "sample", "shopee", True, "Fake Sample Shop", 9),
    ("0f0e0d0c-0b0a-4000-8000-0000000000c4", "sandbox", "shopee", True, "Fake Sandbox", 3),
    ("0f0e0d0c-0b0a-4000-8000-0000000000c5", "real", "shopee", False, "Fake Inactive", 7),
]
_PLAT = {"gmv": 123456789, "orders": 4321, "days": 7}
_DAILY = {
    "ads_spend": 9876543, "profit": 2345678, "buyer_paid_known": 100000000,
    "known_cost_gmv": 120000000, "key_days": 7, "days": 7, "profit_days": 7, "line_days": 7,
    "orders": 4321, "line_orders": 4321,
}  # fmt: skip
_API = {
    "gmv": Decimal(123456789), "orders": Decimal(4321),
    "aov": Decimal(123456789) / Decimal(4321), "ads": Decimal(9876543),
    "profit": Decimal(2345678), "margin_gross": None, "margin_contribution": None,
    "margin": Decimal(2345678) / Decimal(100000000) * 100,
}  # fmt: skip


@pytest.fixture()
def fake_db(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A fake read-only DB: `shops` answers the discovery SQL like Postgres would (is_active and
    kind in :kinds); sql_rows / in_process_api are doubles keyed by shop id. No real database."""
    seen: dict[str, Any] = {"events": [], "kinds": None, "api_shops": []}
    shops = list(FAKE_SHOPS)
    seen["shops"] = shops

    class Rows:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self.rows = rows

        def mappings(self) -> Rows:
            return self

        def all(self) -> list[dict[str, Any]]:
            return self.rows

    class Sess:
        async def __aenter__(self) -> Sess:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> Rows:
            sql = str(stmt)
            assert "from shops where is_active" in sql, sql  # only discovery reaches the DB
            assert seen["events"][-1] == "read-only", "discovery before assert_read_only"
            seen["events"].append("discover")
            seen["kinds"] = list((params or {})["kinds"])
            return Rows(
                [
                    {"id": sid, "kind": kind, "platform": plat}
                    for sid, kind, plat, active, _name, _n in shops
                    if active and kind in seen["kinds"]
                ]
            )

        async def rollback(self) -> None:
            seen["events"].append("rollback")

    async def fake_ro(_s: Any) -> None:
        seen["events"].append("read-only")

    async def fake_sql(_s: Any, sid: Any, platform: str, win: Any) -> tuple[dict, dict]:
        n = next(o for i, *_r, o in shops if i == str(sid))
        if not n:
            return {"gmv": None, "orders": None, "days": 0}, {"days": 0, "orders": None}
        return dict(_PLAT), dict(_DAILY)

    async def fake_api(_s: Any, sid: Any, platform: str, win: Any) -> dict[str, Any]:
        seen["api_shops"].append(str(sid))
        return dict(_API)

    async def _dispose() -> None:
        seen["events"].append("dispose")

    class FakeEngine:
        dispose = staticmethod(_dispose)

    monkeypatch.setattr(live.smoke, "ro_engine", lambda: FakeEngine())
    monkeypatch.setattr(live.smoke, "assert_read_only", fake_ro)
    monkeypatch.setattr("sqlalchemy.ext.asyncio.async_sessionmaker", lambda *a, **k: Sess)

    async def fake_built(_s: Any, sid: Any, win: Any) -> list[Any]:
        # every day of the window is built (t13): these tests keep their pre-t13 meaning
        return [win.start + dt.timedelta(days=i) for i in range(win.days)]

    monkeypatch.setattr(live, "sql_rows", fake_sql)
    monkeypatch.setattr(live, "built_days", fake_built)
    monkeypatch.setattr(live, "in_process_api", fake_api)
    monkeypatch.delenv("JULI_API_TOKEN", raising=False)
    return seen


def _all_shops(tmp_path: Path, *extra: str) -> int:
    return live.main(
        [
            "--all-shops", *extra, "--end", "2026-12-07", "--summary-only", "--tag", TAG,
            "--out", str(tmp_path / f"{TAG}.txt"), "--api-json", str(tmp_path / "api.json"),
        ]
    )  # fmt: skip


def test_all_shops_discovers_checks_every_active_shop_and_prints_only_counts(
    tmp_path: Path, fake_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    rc = _all_shops(tmp_path)
    cap = capsys.readouterr()
    assert rc == 0
    # discovery ran in a READ ONLY transaction asked for sample + real only
    assert fake_db["events"][:3] == ["read-only", "discover", "rollback"]
    assert fake_db["kinds"] == ["sample", "real"]
    # 3 shops (sample, real, real-without-orders skipped); sandbox and inactive are not checked
    assert cap.out == (
        f"LIVE_CHECK tag={TAG} shops=3 metrics=16 new=0 pre_existing=0 unverifiable=4"
        " stale=0 real=1\n"
    )
    assert sorted(fake_db["api_shops"]) == [FAKE_SHOPS[0][0], FAKE_SHOPS[2][0]]
    # S3: the public line carries counts only: no id (or prefix), no name, no kind, no number
    rest = cap.out.replace(f"tag={TAG}", "")
    assert re.findall(r"\d+", rest) == ["3", "16", "0", "0", "4", "0", "1"]
    public = cap.out.replace(" real=", " ")  # the count's field name, not a shop's kind
    for sid, kind, _p, _a, name, _n in FAKE_SHOPS:
        assert sid[:8] not in public and name not in public and kind not in public
    # the table (VPS only) lists the skipped shop and the discovery note; sample shop first
    table = (tmp_path / f"{TAG}.txt").read_text()
    assert "note: discovered 3 active shop(s) of kind sample, real" in table
    assert f"-- real {FAKE_SHOPS[1][0][:8]} (tiktok): skipped (no data)" in table
    assert "MISMATCH" not in table and "sandbox" not in table
    data = json.loads((tmp_path / "api.json").read_text())
    assert [s["label"] for s in data["shops"]] == [
        f"sample {FAKE_SHOPS[2][0][:8]} (shopee)",
        f"real {FAKE_SHOPS[0][0][:8]} (shopee)",
        f"real {FAKE_SHOPS[1][0][:8]} (tiktok)",
    ]
    assert [s["skipped"] for s in data["shops"]] == [False, False, True]
    assert data["shops"][2]["values"]["gmv"] is None
    assert data["shops"][0]["values"]["gmv"] == "123456789"


def test_all_shops_refuses_to_pass_when_no_real_shop_with_data_is_compared(
    tmp_path: Path, fake_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """GAP-live-check-real-shop: the sample alone never passes (CLAUDE.md deploy rule, D364)."""
    sid, kind, plat, active, name, _n = FAKE_SHOPS[0]
    fake_db["shops"][0] = (sid, kind, plat, active, name, 0)  # the one real shop with data: none
    rc = _all_shops(tmp_path)
    cap = capsys.readouterr()
    assert rc == 2
    assert cap.out == f"LIVE_CHECK tag={TAG} error=no-real-shop-comparable\n"
    assert "no real shop with data in the window was compared" in cap.err
    assert "state.py live-waive" in cap.err
    # the table is still written on the VPS, for the owner to read
    assert "skipped (no data)" in (tmp_path / f"{TAG}.txt").read_text()


def test_all_shops_rotation_never_picks_a_real_shop_without_data(
    tmp_path: Path, fake_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """Rotation over the real shops with data: shop D (no orders) is noted, never rotated in."""
    rc = _all_shops(tmp_path, "--rotate", "1", "--real-per-deploy", "1")
    cap = capsys.readouterr()
    assert rc == 0
    assert cap.out.endswith(" real=1\n")
    table = (tmp_path / f"{TAG}.txt").read_text()
    assert f"no data in window (not rotated in): real {FAKE_SHOPS[1][0][:8]} (tiktok)" in table
    assert f"-- real {FAKE_SHOPS[0][0][:8]} (shopee)" in table
    assert FAKE_SHOPS[1][0] not in fake_db["api_shops"]


def test_default_end_is_the_latest_built_day_and_a_stuck_chain_fails(
    tmp_path: Path, fake_db: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    yesterday = dt.date(2026, 12, 30)
    monkeypatch.setattr(live.smoke, "yesterday_vn", lambda *a: yesterday)
    built = {"day": dt.date(2026, 12, 29)}

    async def fake_built(_args: Any, y: dt.date) -> dt.date | None:
        assert y == yesterday
        return built["day"]

    monkeypatch.setattr(live, "latest_built_day", fake_built)
    argv = [
        "--all-shops", "--summary-only", "--tag", TAG,
        "--out", str(tmp_path / f"{TAG}.txt"), "--api-json", str(tmp_path / "api.json"),
    ]  # fmt: skip
    assert live.main(argv) == 0
    capsys.readouterr()
    table = (tmp_path / f"{TAG}.txt").read_text()
    assert table.startswith("window 2026-12-23..2026-12-29 ")  # yesterday is not built yet
    assert "note: end day 2026-12-29 (latest built day; yesterday 2026-12-30, Vietnam)" in table
    built["day"] = dt.date(2026, 12, 27)  # 3 days before yesterday: the chain is stuck
    assert live.main(argv) == 2
    cap = capsys.readouterr()
    assert cap.out == f"LIVE_CHECK tag={TAG} error=chain-stale\n"
    assert "the latest built day is 2026-12-27" in cap.err


def test_all_shops_include_sandbox_adds_the_sandbox_shop(
    tmp_path: Path, fake_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    rc = _all_shops(tmp_path, "--include-sandbox")
    assert rc == 0
    assert fake_db["kinds"] == ["sample", "real", "sandbox"]
    assert capsys.readouterr().out.startswith(f"LIVE_CHECK tag={TAG} shops=4 metrics=24 ")
    labels = [s["label"] for s in json.loads((tmp_path / "api.json").read_text())["shops"]]
    assert labels[0].startswith("sample ") and labels[-1].startswith("sandbox ")


def test_all_shops_refuses_below_two_shops_and_says_why(
    tmp_path: Path, fake_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    fake_db["shops"][:] = [FAKE_SHOPS[2], FAKE_SHOPS[3], FAKE_SHOPS[4]]  # 1 active sample/real
    rc = _all_shops(tmp_path)
    cap = capsys.readouterr()
    assert rc == 2
    assert cap.out == f"LIVE_CHECK tag={TAG} error=too-few-shops\n"
    assert "discovery found 1 active shop(s) of kind sample, real" in cap.err
    assert "at least 2" in cap.err
    assert fake_db["api_shops"] == [] and not (tmp_path / f"{TAG}.txt").exists()


def test_max_shops_caps_with_a_clear_note() -> None:
    rows = [
        {"id": f"0f0e0d0c-0b0a-4000-8000-00000000{i:04d}", "kind": k, "platform": "shopee"}
        for i, k in enumerate(["real", "real", "sample", "real", "real"])
    ]
    shops, notes = live.pick_shops(rows, live.DISCOVER_KINDS, 3)
    assert [s.label.split()[0] for s in shops] == ["sample", "real", "real"]
    assert [str(s.id)[-4:] for s in shops] == ["0002", "0000", "0001"]
    assert notes == [
        "discovered 5 active shop(s) of kind sample, real",
        "capped: checked the first 3 of 5 discovered shops (--max-shops 3); the rest were not "
        "checked",
    ]
    _, uncapped = live.pick_shops(rows, live.DISCOVER_KINDS, live.DEFAULT_MAX_SHOPS)
    assert live.DEFAULT_MAX_SHOPS == 50 and len(uncapped) == 1
    win = live.Window(dt.date(2026, 12, 1), dt.date(2026, 12, 7))
    assert "note: capped: checked the first 3 of 5" in live.render(win, [], "x", notes)
    with pytest.raises(live.TooFewShops, match="found 1 active"):
        live.pick_shops(rows[:1], live.DISCOVER_KINDS, 50)


def test_has_no_orders_reads_every_stored_layer() -> None:
    assert live.has_no_orders({"orders": None}, {"orders": 0, "line_orders": None})
    assert not live.has_no_orders({"orders": None}, {"orders": 0, "line_orders": 2})
    assert not live.has_no_orders({"orders": 1}, {})


@pytest.mark.parametrize(
    ("argv", "msg"),
    [
        (["--all-shops", "--max-shops", "1"], "--max-shops must be at least 2"),
        (["--shop", SHOP_ID, "--include-sandbox"], "--include-sandbox needs --all-shops"),
        (["--all-shops", "--shop", SHOP_ID], "not allowed with argument"),
        ([], "one of the arguments --all-shops --shop is required"),
    ],
)
def test_all_shops_argument_rules(
    argv: list[str], msg: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        live.main(argv)
    assert exc.value.code == 2
    assert msg in capsys.readouterr().err


# ---------------------------------------------------------------------------- VPS script
def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture()
def vps(tmp_path: Path) -> dict[str, Any]:
    home = tmp_path / "home"
    canon = home / "Juli-AI-v2"
    canon.mkdir(parents=True)
    _git(canon, "init", "-q", "-b", "main")
    _git(canon, "config", "user.email", "t@example.invalid")
    _git(canon, "config", "user.name", "t")
    (canon / "x").write_text("x")
    _git(canon, "add", "-A")
    _git(canon, "commit", "-qm", "x")
    sha = _git(canon, "rev-parse", "HEAD")
    rel = home / "releases" / "r1"
    (rel / ".venv" / "bin").mkdir(parents=True)
    (home / "releases" / "current").symlink_to(rel)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "LIVE_CHECK_ENV": str(home / "juli-live-check.env"),
    }
    return {"home": home, "sha": sha, "env": env, "py": rel / ".venv" / "bin" / "python"}


def _vps(v: dict[str, Any], mode: str = "live") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(REPO / "infra/scripts/live-check-vps.sh"), mode, TAG, v["sha"]],
        env=v["env"],
        capture_output=True,
        text=True,
    )


def test_vps_script_without_config_prints_one_line_and_fails(vps: dict[str, Any]) -> None:
    r = _vps(vps)
    assert r.returncode == 2
    assert r.stdout == f"LIVE_CHECK tag={TAG} error=no-config\n"
    assert r.stderr == ""


def test_vps_script_passes_only_the_counts_line_and_live_checks_exit(vps: dict[str, Any]) -> None:
    home = vps["home"]
    (home / ".juli-prod-ro.dsn").write_text("postgresql://ro@example.invalid/db\n")
    (home / "juli-live-check.env").write_text("LIVE_SCREEN_EMAIL=a\nLIVE_SCREEN_PASSWORD=b\n")
    vps["py"].write_text(
        "#!/usr/bin/env bash\n"
        'echo "$@" > "$HOME/args.txt"\n'
        f"echo 'window 2026-12-01..2026-12-07 shop {SHOP_ID} gmv 123456'\n"
        f"echo 'LIVE_CHECK tag={TAG} shops=2 metrics=16 new=1 pre_existing=0 unverifiable=4'\n"
        "echo 'traceback 42' >&2\n"
        "exit 1\n"
    )
    vps["py"].chmod(0o755)
    r = _vps(vps)
    assert r.returncode == 1
    # B10: the line ends with the disk the deploy left (`disk=NN%`), the only other digits
    assert re.fullmatch(
        rf"LIVE_CHECK tag={TAG} shops=2 metrics=16 new=1 pre_existing=0 unverifiable=4 "
        r"disk=\d{1,3}%\n",
        r.stdout,
    )
    assert r.stderr == ""
    args = (home / "args.txt").read_text().split()
    assert args[:2] == ["fasttrack/bin/live_check.py", "--all-shops"]  # D364: never named shops
    assert "--shop" not in args
    for flag in ("--summary-only", "--baseline", "--out", "--api-json", "--dsn-file"):
        assert flag in args
    assert args[args.index("--window") + 1] == "7d"
    assert args[args.index("--out") + 1] == str(home / "live-checks" / f"{TAG}.txt")
    assert args[args.index("--baseline") + 1] == str(home / "live-checks" / "baseline.txt")
    assert "traceback 42" in (home / "live-checks" / f"{TAG}.err").read_text()


def _vps_args(v: dict[str, Any], *extra: str) -> list[str]:
    home = v["home"]
    (home / ".juli-prod-ro.dsn").write_text("postgresql://ro@example.invalid/db\n")
    (home / "juli-live-check.env").write_text("LIVE_SCREEN_EMAIL=a\n")
    v["py"].write_text(
        "#!/usr/bin/env bash\n"
        'echo "$@" > "$HOME/args.txt"\n'
        f"echo 'LIVE_CHECK tag={TAG} shops=4 metrics=16 new=0 pre_existing=0 unverifiable=0'\n"
    )
    v["py"].chmod(0o755)
    r = subprocess.run(
        ["bash", str(REPO / "infra/scripts/live-check-vps.sh"), "live", TAG, v["sha"], *extra],
        env=v["env"], capture_output=True, text=True,
    )  # fmt: skip
    assert r.returncode == 0, r.stdout + r.stderr
    return (home / "args.txt").read_text().split()


def test_vps_script_rotates_with_a_numeric_fourth_argument(vps: dict[str, Any]) -> None:
    args = _vps_args(vps, "7")
    assert args[args.index("--rotate") + 1] == "7"
    assert "--all-shops" in args


@pytest.mark.parametrize("extra", [(), ("",), ("x7",)])
def test_vps_script_without_a_numeric_rotation_checks_every_shop(
    vps: dict[str, Any], extra: tuple[str, ...]
) -> None:
    assert "--rotate" not in _vps_args(vps, *extra)


def test_vps_script_current_sha_resolves_the_live_release(vps: dict[str, Any]) -> None:
    (vps["home"] / "releases" / "r1").rename(vps["home"] / "releases" / vps["sha"][:7])
    (vps["home"] / "releases" / "current").unlink()
    (vps["home"] / "releases" / "current").symlink_to(vps["home"] / "releases" / vps["sha"][:7])
    vps["py"] = vps["home"] / "releases" / vps["sha"][:7] / ".venv" / "bin" / "python"
    args = _vps_args({**vps, "sha": "current"})
    assert "--all-shops" in args and "--rotate" not in args


def test_vps_script_without_readonly_dsn_refuses(vps: dict[str, Any]) -> None:
    (vps["home"] / "juli-live-check.env").write_text("LIVE_SCREEN_EMAIL=a\n")
    r = _vps(vps)
    assert (r.returncode, r.stdout) == (2, f"LIVE_CHECK tag={TAG} error=no-readonly-dsn\n")


def _fake_live_py(v: dict[str, Any], body: str) -> None:
    v["py"].write_text('#!/usr/bin/env bash\necho "$@" > "$HOME/args.txt"\n' + body)
    v["py"].chmod(0o755)


def test_vps_script_ignores_a_leftover_shop_list_with_one_word(vps: dict[str, Any]) -> None:
    """D364: LIVE_CHECK_SHOPS is no longer read; a leftover key adds ` ignored=LIVE_CHECK_SHOPS`
    to the one line, the ids never reach live_check.py, and state.py still parses the line."""
    home = vps["home"]
    (home / ".juli-prod-ro.dsn").write_text("postgresql://ro@example.invalid/db\n")
    (home / "juli-live-check.env").write_text(f"LIVE_CHECK_SHOPS={SHOP_ID}\n")
    _fake_live_py(
        vps, f"echo 'LIVE_CHECK tag={TAG} shops=3 metrics=16 new=0 pre_existing=0 unverifiable=4'\n"
    )
    r = _vps(vps)
    assert r.returncode == 0
    assert re.fullmatch(
        rf"LIVE_CHECK tag={TAG} shops=3 metrics=16 new=0 pre_existing=0 unverifiable=4 "
        r"disk=\d{1,3}% ignored=LIVE_CHECK_SHOPS\n",
        r.stdout,
    )
    args = (home / "args.txt").read_text()
    assert SHOP_ID not in args and "--all-shops" in args.split()
    parsed = state.parse_live_line(r.stdout) or {}
    assert isinstance(parsed.pop("disk"), int)  # B10
    assert parsed == {
        "tag": TAG, "shops": 3, "metrics": 16, "new": 0, "pre": 0, "unverifiable": 4,
    }  # fmt: skip


def test_vps_script_passes_live_checks_own_error_word(vps: dict[str, Any]) -> None:
    home = vps["home"]
    (home / ".juli-prod-ro.dsn").write_text("postgresql://ro@example.invalid/db\n")
    (home / "juli-live-check.env").write_text("LIVE_SCREEN_EMAIL=a\n")
    _fake_live_py(
        vps,
        f"echo 'LIVE_CHECK tag={TAG} error=too-few-shops'\n"
        "echo 'refusing to run: discovery found 1' >&2\nexit 2\n",
    )
    r = _vps(vps)
    assert (r.returncode, r.stdout, r.stderr) == (
        2, f"LIVE_CHECK tag={TAG} error=too-few-shops\n", ""
    )  # fmt: skip
    assert "found 1" in (home / "live-checks" / f"{TAG}.err").read_text()


def test_vps_screen_mode_without_login_or_playwright(vps: dict[str, Any]) -> None:
    home = vps["home"]
    (home / "juli-live-check.env").write_text("LIVE_CHECK_DSN_FILE=/nonexistent\n")
    r = _vps(vps, "screen")
    assert (r.returncode, r.stdout) == (2, f"SCREEN_WALK tag={TAG} error=no-login\n")
    (home / "juli-live-check.env").write_text("LIVE_SCREEN_EMAIL=a\nLIVE_SCREEN_PASSWORD=b\n")
    (home / "live-checks" / TAG).mkdir(parents=True, exist_ok=True)
    (home / "live-checks" / TAG / "api.json").write_text("{}")
    r = _vps(vps, "screen")
    assert (r.returncode, r.stdout) == (2, f"SCREEN_WALK tag={TAG} error=no-playwright\n")


# ---------------------------------------------------------------------------- state.py
@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """base -> old batch head (deployed by the previous tag) -> new batch head (this tag)."""
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    shas = {}
    for name in ("base", "old", "new", "later"):
        (r / name).write_text(name)
        _git(r, "add", "-A")
        _git(r, "commit", "-qm", name)
        shas[name] = _git(r, "rev-parse", "HEAD")
    monkeypatch.chdir(r)
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    with state.locked_state() as st:
        st["batches"] = {
            "fasttrack/batch-old": {"head": shas["old"], "base": shas["base"], "status": "merged"},
            "fasttrack/batch-new": {"head": shas["new"], "base": shas["old"], "status": "merged"},
            "fasttrack/batch-later": {
                "head": shas["later"],
                "base": shas["new"],
                "status": "ready",
            },
        }
        st["slices"] = {
            "fasttrack/batch-new/s1": {"state": "ready"},
            "fasttrack/batch-new/s2": {"state": "ready"},
            "fasttrack/batch-new/s3": {"state": "in progress"},
            "fasttrack/batch-old/s0": {"state": "ready"},
            "fasttrack/batch-later/s9": {"state": "ready"},
        }
        st["items"] = [
            {"id": "X1", "batch": "fasttrack/batch-new", "track": "s2", "status": "doing"}
        ]
        st["tags"] = [
            {
                "tag": "fasttrack-deploy-20261207T1000Z",
                "sha": shas["old"],
                "at": "2026-12-07T10:00:00Z",
                "conclusion": "success",
                "run_id": 1,
                "live_job": "absent",
            },
            {
                "tag": TAG,
                "sha": shas["new"],
                "at": "2026-12-08T12:00:00Z",
                "conclusion": "failure",
                "run_id": 2,
            },
        ]
    return shas


def _st() -> dict[str, Any]:
    return state.read_state()


def test_live_result_new_zero_auto_fills_done_for_the_tags_ready_slices(repo: dict) -> None:
    rc = state.main(
        ["live-result", TAG, "--new", "0", "--pre", "1", "--metrics", "16", "--run-id", "2"]
    )
    assert rc == 0
    st = _st()
    t = st["tags"][1]
    assert {k: t["live"][k] for k in ("new", "pre", "metrics", "run_id")} == {
        "new": 0,
        "pre": 1,
        "metrics": 16,
        "run_id": 2,
    }
    s = st["slices"]
    assert s["fasttrack/batch-new/s1"]["state"] == "done"
    assert s["fasttrack/batch-new/s1"]["live_evidence"] == "live-check run 2: metrics 16 new 0"
    assert s["fasttrack/batch-new/s1"]["tag"] == TAG
    assert s["fasttrack/batch-new/s2"]["state"] == "ready"  # open item X1
    assert s["fasttrack/batch-new/s3"]["state"] == "in progress"  # never ready
    assert s["fasttrack/batch-old/s0"]["state"] == "done"  # contained in the tag too
    assert s["fasttrack/batch-later/s9"]["state"] == "ready"  # not in the tag
    assert not [i for i in st["items"] if i["id"].startswith("LIVE-")]


def test_live_result_keeps_a_slice_that_owes_a_screen_walk_open(repo: dict) -> None:
    """T3d x T7: a clean live check never closes a slice whose SCREEN walk is still due."""
    with state.locked_state() as st:
        st["slices"]["fasttrack/batch-new/s1"]["screen"] = "due"
    rc = state.main(
        ["live-result", TAG, "--new", "0", "--pre", "0", "--metrics", "16", "--run-id", "2"]
    )
    assert rc == 0
    s = _st()["slices"]
    assert s["fasttrack/batch-new/s1"]["state"] == "ready"
    assert s["fasttrack/batch-old/s0"]["state"] == "done"


def test_live_result_new_mismatch_adds_a_critical_item_to_the_batches_the_tag_brought(
    repo: dict,
) -> None:
    rc = state.main(
        ["live-result", TAG, "--new", "2", "--pre", "0", "--metrics", "16", "--run-id", "2"]
    )
    assert rc == 0
    st = _st()
    live_items = [i for i in st["items"] if i["id"] == "LIVE-20261208T1200Z"]
    assert [(i["batch"], i["severity"], i["status"], i["track"]) for i in live_items] == [
        ("fasttrack/batch-new", "critical", "todo", "live")
    ]
    assert st["slices"]["fasttrack/batch-new/s1"]["state"] == "ready"
    # recording twice does not duplicate the item
    state.main(["live-result", TAG, "--new", "2", "--pre", "0", "--metrics", "16", "--run-id", "2"])
    assert len([i for i in _st()["items"] if i["id"] == "LIVE-20261208T1200Z"]) == 1


def test_live_mismatch_goes_only_to_fresh_batches_not_every_contained_one(repo: dict) -> None:
    """PS-3: batch-old is contained in the tag but the previous tag already had it."""
    state.main(["live-result", TAG, "--new", "3", "--pre", "0", "--metrics", "9", "--run-id", "2"])
    rows = [i for i in _st()["items"] if i["id"].startswith("LIVE-")]
    assert [i["batch"] for i in rows] == ["fasttrack/batch-new"]


def test_live_mismatch_with_no_fresh_batch_files_one_row_on_the_latest_merged(repo: dict) -> None:
    with state.locked_state() as st:
        st["tags"][0]["sha"] = repo["new"]  # the previous tag already contains both batches
        st["batches"]["fasttrack/batch-old"]["updated_at"] = "2026-12-01T00:00:00Z"
        st["batches"]["fasttrack/batch-new"]["updated_at"] = "2026-12-05T00:00:00Z"
    state.main(["live-result", TAG, "--new", "1", "--pre", "0", "--metrics", "9", "--run-id", "2"])
    rows = [i for i in _st()["items"] if i["id"].startswith("LIVE-")]
    assert [i["batch"] for i in rows] == ["fasttrack/batch-new"]


def test_live_dupes_lists_ids_with_several_open_rows_and_writes_nothing(
    repo: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    def row(item_id: str, batch: str, status: str) -> dict[str, Any]:
        return {"id": item_id, "batch": batch, "track": "live", "status": status}

    with state.locked_state() as st:
        st["items"] += [
            row("LIVE-A", "b1", "todo"),
            row("LIVE-A", "b2", "doing"),
            row("LIVE-A", "b3", "done"),
            row("LIVE-B", "b1", "todo"),
            row("LIVE-C", "b1", "todo"),
            row("LIVE-C", "b2", "todo"),
        ]
    before = (state.state_dir() / "STATE.json").read_text()
    capsys.readouterr()
    assert state.main(["live-dupes"]) == 0
    out = capsys.readouterr().out
    assert "2 LIVE ids with more than one open row (4 rows)" in out
    assert "LIVE-A (2 open rows): b1, b2" in out and "LIVE-C (2 open rows): b1, b2" in out
    assert "LIVE-B" not in out
    assert (state.state_dir() / "STATE.json").read_text() == before


def test_live_result_for_an_unknown_tag_is_refused(repo: dict) -> None:
    assert state.main(["live-result", "nope", "--new", "0", "--pre", "0", "--metrics", "1"]) == 1


NOW = dt.datetime(2026, 12, 8, 14, 0, tzinfo=dt.UTC)


def _gate(fetch: Any = None, now: dt.datetime = NOW) -> tuple[list[str], list[str]]:
    with state.locked_state() as st:
        return state.live_gate(st, now_ts=now, fetch=fetch)


def test_live_gate_reads_the_deploy_job_not_the_run_and_blocks_a_new_mismatch(repo: dict) -> None:
    info = {
        "deploy": "success",
        "live_job": "failure",
        "live": {"tag": TAG, "shops": 2, "metrics": 16, "new": 3, "pre": 0, "unverifiable": 4},
        "screen_job": "success",
        "screen": {"tag": TAG, "screens": 5, "mismatches": 0, "failed": 0},
    }
    probs, _ = _gate(fetch=lambda run_id: info)
    assert len(probs) == 1
    assert probs[0].startswith(f"{TAG} has 3 NEW live mismatch(es) (live-check run 2)")
    t = _st()["tags"][1]
    assert t["deploy_conclusion"] == "success"
    assert t["live"]["screen"]["screens"] == 5
    assert any(i["id"] == "LIVE-20261208T1200Z" for i in _st()["items"])
    # CLI form, state only
    assert state.main(["live-gate", "--no-fetch"]) == 1


def test_live_waive_needs_owner_and_reason_then_unblocks(repo: dict) -> None:
    state.main(["live-result", TAG, "--new", "1", "--pre", "0", "--metrics", "16", "--run-id", "2"])
    with state.locked_state() as st:
        st["tags"][1]["deploy_conclusion"] = "success"
    assert state.main(["live-waive", TAG, "--approved-by", "agent", "--reason", "x"]) == 1
    assert (
        state.main(["live-waive", TAG, "--approved-by", "owner 2026-12-08", "--reason", " "]) == 1
    )
    assert (
        state.main(["live-waive", TAG, "--approved-by", "owner 2026-12-08", "--reason", "known"])
        == 0
    )
    probs, notes = _gate()
    assert probs == []
    assert notes == [f"live gate: {TAG} waived by owner 2026-12-08 (known)"]


def test_live_gate_no_result_blocks_after_60_minutes_only(repo: dict) -> None:
    with state.locked_state() as st:
        st["tags"][1].update(deploy_conclusion="success", live_job="cancelled")
    probs, notes = _gate(now=dt.datetime(2026, 12, 8, 12, 30, tzinfo=dt.UTC))
    assert probs == [] and notes == [f"live gate: {TAG} live result pending (30 min after the tag)"]
    probs, _ = _gate(now=dt.datetime(2026, 12, 8, 13, 0, tzinfo=dt.UTC))
    assert probs and probs[0].startswith(f"{TAG} has no live result 60+ min after it was tagged")


def test_live_gate_skips_a_failed_deploy_and_accepts_a_run_without_the_job(repo: dict) -> None:
    with state.locked_state() as st:
        st["tags"][1].update(deploy_conclusion="failure", live_job="skipped")
    probs, notes = _gate()
    assert probs == []
    assert notes == [
        "live gate: fasttrack-deploy-20261207T1000Z's run has no live-check job (before W52): "
        "not required"
    ]


def test_live_gate_clean_result_passes(repo: dict) -> None:
    state.main(["live-result", TAG, "--new", "0", "--pre", "2", "--metrics", "16", "--run-id", "2"])
    with state.locked_state() as st:
        st["tags"][1]["deploy_conclusion"] = "success"
    assert _gate() == ([], [f"live gate: {TAG} live result new 0 (metrics 16)"])


def test_run_live_jobs_reads_conclusions_and_the_last_counts_lines() -> None:
    jobs = {
        "jobs": [
            {"id": 11, "name": "Deploy to the VPS", "conclusion": "success"},
            {"id": 12, "name": "Live check on the VPS (counts only)", "conclusion": "failure"},
            {
                "id": 13,
                "name": "Screen walk on the VPS (counts only)",
                "conclusion": None,
                "status": "in_progress",
            },
        ]
    }
    logs = {
        "/repos/thienphung00/Juli-AI/actions/jobs/12/logs": (
            "2026-12-08T12:30:00.0Z ======CMD======\n"
            f"2026-12-08T12:31:00.1Z LIVE_CHECK tag={TAG} shops=2 metrics=16 new=1 "
            "pre_existing=2 unverifiable=4\n"
        )
    }
    asked: list[str] = []

    def get_text(path: str) -> str:
        asked.append(path)
        return logs[path]

    info = state.run_live_jobs(9, get_json=lambda p: jobs, get_text=get_text)
    assert info == {
        "deploy": "success",
        "live_job": "failure",
        "live": {"tag": TAG, "shops": 2, "metrics": 16, "new": 1, "pre": 2, "unverifiable": 4},
        "screen_job": "in_progress",
        "screen": None,
    }
    assert asked == ["/repos/thienphung00/Juli-AI/actions/jobs/12/logs"]  # unfinished job: no log
    old_run = state.run_live_jobs(
        9, get_json=lambda p: {"jobs": jobs["jobs"][:1]}, get_text=get_text
    )
    assert (old_run["live_job"], old_run["screen_job"]) == ("absent", "absent")


def test_screen_line_parses() -> None:
    assert state.parse_screen_line(f"x SCREEN_WALK tag={TAG} screens=5 mismatches=1 failed=0") == {
        "tag": TAG,
        "screens": 5,
        "mismatches": 1,
        "failed": 0,
    }
    assert state.parse_live_line("nothing here") is None


# ---------------------------------------------------------------------------- deploy_watch.py
def test_deploy_watch_survives_two_transient_errors(
    repo: dict, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = {"n": 0}
    run = {"id": 2, "status": "completed", "conclusion": "success", "html_url": "u"}

    def flaky_get(path: str) -> Any:
        if "workflows/fasttrack-deploy.yml/runs" in path:
            calls["n"] += 1
            if calls["n"] <= 2:
                raise RuntimeError("GET x: curl: (35) TLS connect error")
            return {"workflow_runs": [run]}
        if path.endswith("/runs/2/jobs?per_page=100"):
            return {
                "jobs": [
                    {"id": 11, "name": "Deploy to the VPS", "conclusion": "success"},
                    {
                        "id": 12,
                        "name": "Live check on the VPS (counts only)",
                        "conclusion": "success",
                    },
                ]
            }
        raise AssertionError(path)

    def get_text(path: str) -> str:
        return f"LIVE_CHECK tag={TAG} shops=2 metrics=16 new=0 pre_existing=1 unverifiable=4\n"

    sleeps: list[float] = []
    monkeypatch.setattr(dw.state, "github_get", flaky_get)
    monkeypatch.setattr(dw.state, "github_get_text", get_text)
    # Stub the name `time` inside deploy_watch, not the global time.sleep: main() also runs
    # `git` through subprocess.run(timeout=...) (warn_if_stale_tooling), and CPython's
    # Popen._wait calls the global time.sleep(0.001) when the child is not reaped on the first
    # poll, which a loaded runner hits at random. Only deploy_watch's own backoff is recorded.
    monkeypatch.setattr(dw, "time", types.SimpleNamespace(sleep=sleeps.append))
    assert dw.main([TAG, "--once"]) == 0
    assert calls["n"] == 3
    assert sleeps == [2.0, 4.0]
    out = capsys.readouterr().out
    assert "network: try 1/5 failed" in out and "network: try 2/5 failed" in out
    t = _st()["tags"][1]
    assert t["conclusion"] == "success" and t["deploy_conclusion"] == "success"
    assert t["live"]["new"] == 0 and t["live"]["metrics"] == 16 and t["live"]["run_id"] == 2
    assert _st()["slices"]["fasttrack/batch-new/s1"]["state"] == "done"


def test_deploy_watch_gives_up_with_a_clear_message(
    repo: dict, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def down(path: str) -> Any:
        raise RuntimeError("curl: (35) TLS connect error")

    monkeypatch.setattr(dw.state, "github_get", down)
    monkeypatch.setattr(dw.time, "sleep", lambda s: None)
    assert dw.main([TAG, "--once"]) == 3
    out = capsys.readouterr().out
    assert f"{TAG}: GitHub unreachable, giving up after 5 tries" in out
    assert "TLS connect error" in out


# ---------------------------------------------------------------------------- workflow + tag gate
WF = REPO / ".github" / "workflows" / "fasttrack-deploy.yml"


@pytest.mark.parametrize(
    ("job", "mode", "needs"),
    [
        ("live-check", "live", ["validate", "deploy", "live-scope"]),
        ("screen-walk", "screen", ["validate", "deploy", "live-check", "live-scope"]),
    ],
)
def test_workflow_runs_the_vps_script_over_the_deploy_ssh_action(
    job: str, mode: str, needs: list[str]
) -> None:
    wf = yaml.safe_load(WF.read_text())
    jobs = wf["jobs"]
    j = jobs[job]
    assert j["needs"] == needs
    assert j["if"] == "${{ !cancelled() && needs.deploy.result == 'success' }}"
    assert j["environment"] == "production"
    # EG-5: a runner-side "unchanged - skipped" step, then the ssh action (the only step with data)
    assert [s.get("uses") for s in j["steps"]] == [None, "appleboy/ssh-action@v1.2.5"]
    step = j["steps"][1]
    deploy_ssh = next(
        s for s in jobs["deploy"]["steps"] if s.get("uses") == "appleboy/ssh-action@v1.2.5"
    )
    for k in ("host", "username", "key", "port"):
        assert step["with"][k] == deploy_ssh["with"][k]
    assert step["with"]["script"] == (
        f'bash "${{HOME}}/Juli-AI-v2/infra/scripts/live-check-vps.sh" {mode} "${{TAG}}" "${{SHA}}" '
        '"${ROTATION}"'
    )
    assert step["with"]["envs"] == "SHA,TAG,ROTATION"
    assert "run" not in step  # nothing runs on the runner: no shop data can reach the log
    assert j["name"].startswith((state.LIVE_JOB_PREFIX, state.SCREEN_JOB_PREFIX))
    assert jobs["deploy"]["name"] == state.DEPLOY_JOB_NAME


def test_no_shop_id_in_the_committed_live_files() -> None:
    uuid_re = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
    for rel in (
        ".github/workflows/fasttrack-deploy.yml",
        "infra/scripts/live-check-vps.sh",
        "apps/demo/e2e/live/screen-walk.spec.ts",
        "apps/demo/e2e/live/screens.json",
        "apps/demo/e2e/live/playwright.live.config.ts",
    ):
        text = (REPO / rel).read_text()
        assert not uuid_re.search(text), rel
    spec = (REPO / "apps/demo/e2e/live/screen-walk.spec.ts").read_text()
    assert "@app-juli.com" not in spec and "password:" not in spec.lower()


def test_tag_deploy_runs_the_live_gate() -> None:
    sh = (REPO / "fasttrack" / "bin" / "tag-deploy.sh").read_text()
    gate = sh.index("fasttrack/state.py live-gate ||")
    assert sh.index("== shared state") < gate < sh.index('TAG="fasttrack-deploy-')


# ---------------------------------------------------------------------------- screen walk selectors
SCREENS = json.loads((REPO / "apps/demo/e2e/live/screens.json").read_text())
SRC = REPO / "apps" / "demo" / "src"
TONG_QUAN = (SRC / "components" / "shopee-analytics" / "tong-quan.tsx").read_text()
#: how each headline testid is built in tong-quan.tsx
EVIDENCE = {
    "sa-tile-gmv": ("data-testid={`sa-tile-${key}`}", 'tile("gmv",'),
    "sa-tile-profit": ("data-testid={`sa-tile-${key}`}", 'tile("profit",'),
    "sa-cost-ads": ("data-testid={`sa-cost-${key}`}", 'line("ads",'),
    "sa-margin": ("data-testid={`sa-${id}`}", 'marginLine("margin",'),
    "sa-tiles": ('data-testid="sa-tiles"',),
}


def test_screen_walk_selectors_exist_in_the_demo_source() -> None:
    ov = SCREENS["overview"]
    ids = [ov["ready"], *(h["testid"] for h in ov["headline"])]
    assert ids == ["sa-tiles", "sa-tile-gmv", "sa-tile-profit", "sa-cost-ads", "sa-margin"]
    for tid in ids:
        for snippet in EVIDENCE[tid]:
            assert snippet in TONG_QUAN, (tid, snippet)
    assert 'className="sa-tile__value"' in TONG_QUAN
    assert {h["metric"] for h in ov["headline"]} <= {m[0] for m in live.METRICS}
    assert set(ov["not_on_screen"]) == {"orders", "aov"}
    for page in [ov, *SCREENS["tabs"]]:
        assert (SRC / "app" / page["path"].strip("/") / "page.tsx").is_file(), page["path"]
    sign_in = SCREENS["sign_in"]
    all_src = "\n".join(p.read_text() for p in (SRC / "components").rglob("*.tsx"))
    for k in ("form", "email_label", "password_label"):
        assert sign_in[k] in all_src, k


def test_b10_headline_values_read_the_value_span_not_the_shift_arrow() -> None:
    """b10 walk: `span >> nth=-1` read the Shift arrow ("▲ 75 %") as the ads value. The cost and
    margin lines are <label span><value span>[<Shift>]: the value is the 2nd direct child span."""
    lines = {h["testid"]: h["value"] for h in SCREENS["overview"]["headline"]}
    assert lines["sa-cost-ads"] == lines["sa-margin"] == ":scope > span:nth-of-type(2)"
    assert "<span>{money(v)}</span>\n        <Shift good={-1}" in TONG_QUAN
    assert "<span>{pp(v, 1)}</span>" in TONG_QUAN


def test_b10_skipped_shop_accepts_the_no_data_card_and_one_switch_item() -> None:
    """b10 walk: a shop the API check skipped shows the no-data card, not the tiles; with one switch
    target the app labels it only "Đổi shop"."""
    ui = (SRC / "components" / "shopee-analytics" / "ui.tsx").read_text()
    assert (
        SCREENS["overview"]["no_data"]
        == '[data-testid^="sa-refusal-"], [data-testid="sa-not-materialized"]'
    )
    assert "data-testid={`sa-refusal-${resource.refusal}`}" in ui
    assert 'testId = "sa-not-materialized"' in ui
    spec = (REPO / "apps/demo/e2e/live/screen-walk.spec.ts").read_text()
    assert "shop.skipped ? tiles.or(empty).first() : tiles" in spec
    assert "(await named.count()) === 0 && (await items.count()) === 1" in spec
    header = (SRC / "components" / "app-shell" / "shop-header.tsx").read_text()
    assert "sampleShop && switchTargets.length === 1 ? SAMPLE_SHOP_SWITCH_LABEL" in header


def test_main_playwright_config_never_runs_the_live_walk() -> None:
    cfg = (REPO / "apps/demo/playwright.config.ts").read_text()
    assert 'testIgnore: ["live/**"]' in cfg
    live_cfg = (REPO / "apps/demo/e2e/live/playwright.live.config.ts").read_text()
    assert 'testMatch: "screen-walk.spec.ts"' in live_cfg and "webServer" not in live_cfg


def test_window_is_carried_in_the_screen_url() -> None:
    spec = (REPO / "apps/demo/e2e/live/screen-walk.spec.ts").read_text()
    assert "ky=tuy-chon&tu=${api.window.start}&den=${api.window.end}" in spec
    params = (SRC / "lib" / "shopee-analytics" / "params.ts").read_text()
    assert '"tuy-chon": "custom"' in params and 'params.get("tu")' in params
    assert asyncio.iscoroutinefunction(live.collect)


# ---------------------------------------------------------------------------- api moved?
API_STEP = "Live API is on the tagged sha (when the api lane changed)"


def _api_step() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    steps = yaml.safe_load(WF.read_text())["jobs"]["deploy"]["steps"]
    return steps, next(s for s in steps if s.get("name") == API_STEP)


def test_api_moved_step_follows_the_health_check_with_full_history() -> None:
    steps, step = _api_step()
    names = [s.get("name") for s in steps]
    i = names.index(API_STEP)
    assert names[i - 2 : i] == [
        "Post-deploy health check (public)",
        "Checkout (history, for the api-lane diff)",
    ]
    co = steps[i - 1]
    assert co["uses"] == "actions/checkout@v7"
    assert co["with"] == {
        "ref": "${{ inputs.sha || github.sha }}",
        "fetch-depth": 0,
        "persist-credentials": False,
    }
    assert step["env"] == {"SHA": "${{ inputs.sha || github.sha }}"}
    # the path filter is deploy.sh's api lane, word for word
    sh = (REPO / "infra/scripts/deploy.sh").read_text()
    lane = re.search(r"api\)\s+printf '%s\\n' (.*?) ;;", sh, re.S)
    assert lane is not None
    want = lane.group(1).replace("\\\n", " ").split()
    got = re.search(
        r'git diff --name-only "\$\{live\}" "\$\{SHA\}" -- (.*?) \| wc', step["run"], re.S
    )
    assert got is not None
    assert got.group(1).replace("\\\n", " ").split() == want
    # it echoes short shas only, never the health body
    echoes = [ln for ln in step["run"].splitlines() if "echo" in ln]
    assert echoes and all("body" not in ln for ln in echoes)
    assert all(":0:8}" in ln for ln in echoes)


def _run_api_step(
    tmp_path: Path, live: str, sha: str, repo_dir: Path
) -> subprocess.CompletedProcess[str]:
    _, step = _api_step()
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "curl").write_text(
        f'#!/usr/bin/env bash\necho \'{{"status": "ok", "sha": "{live}"}}\'\n'
    )
    (bindir / "curl").chmod(0o755)
    (bindir / "sleep").write_text("#!/usr/bin/env bash\nexit 0\n")
    (bindir / "sleep").chmod(0o755)
    env = {"PATH": f"{bindir}:{os.environ['PATH']}", "SHA": sha, "HOME": str(tmp_path)}
    return subprocess.run(
        ["bash", "-c", step["run"]], cwd=repo_dir, env=env, capture_output=True, text=True
    )


@pytest.fixture()
def lane_repo(tmp_path: Path) -> dict[str, Any]:
    r = tmp_path / "lane"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    shas = {}
    for name, path in (("base", "README"), ("docs", "docs/x.md"), ("api", "backend/x.py")):
        (r / path).parent.mkdir(parents=True, exist_ok=True)
        (r / path).write_text(name)
        _git(r, "add", "-A")
        _git(r, "commit", "-qm", name)
        shas[name] = _git(r, "rev-parse", "HEAD")
    return {"dir": r, **shas}


def test_api_moved_step_behaviour(tmp_path: Path, lane_repo: dict[str, Any]) -> None:
    d = lane_repo["dir"]
    base, docs, api = lane_repo["base"], lane_repo["docs"], lane_repo["api"]
    ok = _run_api_step(tmp_path, api, api, d)
    assert (ok.returncode, ok.stdout.strip()) == (0, f"PASS: live API {api[:8]} = tagged {api[:8]}")
    docs_only = _run_api_step(tmp_path, base, docs, d)
    assert docs_only.returncode == 0
    assert docs_only.stdout.strip() == (
        f"PASS: live API {base[:8]}, tagged {docs[:8]}: no api-lane change between them"
    )
    stuck = _run_api_step(tmp_path, docs, api, d)
    assert stuck.returncode == 1
    assert stuck.stdout.strip() == (
        f"::error::the API should have moved but did not: live {docs[:8]}, tagged {api[:8]}"
    )
    unknown = _run_api_step(tmp_path, "unknown", api, d)
    assert unknown.returncode == 1
    assert unknown.stdout.strip() == (
        f"::error::live API sha is unknown or not in this repo's history; tagged {api[:8]}"
    )


# ------------------------------------------------- B7: TikTok lines basis (D381 / D382)
def _tiktok_ref(
    stored: int,
    recount: int,
    cancelled_unpaid: int = 0,
    sale_recount: int | None = None,
    lines_after_build: int = 0,
) -> dict[str, Any]:
    win = live.Window(dt.date(2026, 12, 1), dt.date(2026, 12, 7))
    daily = {
        "line_gmv": stored * 100_000, "line_orders": stored, "recount_orders": recount,
        "recount_sale_orders": recount if sale_recount is None else sale_recount,
        "lines_after_build": lines_after_build,
        "cancelled_unpaid_orders": cancelled_unpaid, "line_days": 7, "days": 7,
    }  # fmt: skip
    return live.reference_from_rows({"gmv": None, "orders": None, "days": 0}, daily, win, "tiktok")


def _tiktok_api(orders: int, gmv: int | None = None) -> dict[str, Decimal | None]:
    gmv = gmv if gmv is not None else orders * 100_000
    keys = ("ads", "profit", "margin_gross", "margin_contribution", "margin")
    return {
        "gmv": Decimal(gmv), "orders": Decimal(orders), "aov": Decimal(gmv) / orders,
        **{k: None for k in keys},
    }  # fmt: skip


def _status(checks: list[Any], metric: str) -> Any:
    return next(c for c in checks if c.metric == metric)


def test_tiktok_headline_equal_to_the_recount_is_ok() -> None:
    ref = _tiktok_ref(stored=157, recount=157)
    got = _status(live.compare(_tiktok_api(157), ref), "orders")
    assert (got.status, got.sql) == (live.OK, Decimal(157))


def test_stored_line_orders_that_differ_from_the_recount_are_stale() -> None:
    ref = _tiktok_ref(stored=125, recount=157, lines_after_build=4)
    got = _status(live.compare(_tiktok_api(157), ref), "orders")  # the API agrees with the recount
    assert got.status == live.MISMATCH
    assert got.cause.startswith("stale: stored line_orders 125 != recount 157")


def test_a_gap_without_lines_written_after_the_build_is_not_stale() -> None:
    ref = _tiktok_ref(stored=125, recount=157, lines_after_build=0)
    assert not ref["stale_lines"]
    got = _status(live.compare(_tiktok_api(157), ref), "orders")
    assert not got.cause.startswith("stale")


def test_paid_then_cancelled_in_the_headline_recount_is_not_stale() -> None:
    # stored 275 excludes 31 paid-then-cancelled; the headline recount (306) keeps them. Like for
    # like (sale recount 275) there is nothing to rebuild, even with lines written after the build.
    ref = _tiktok_ref(stored=275, recount=306, sale_recount=275, lines_after_build=0)
    assert not ref["stale_lines"]
    ref = _tiktok_ref(stored=275, recount=306, sale_recount=275, lines_after_build=3)
    assert not ref["stale_lines"]  # stored == sale recount: nothing to rebuild
    assert ref["orders"] == Decimal(306)


class _SqliteSession:
    """Runs the live_check SQL (portable FILTER aggregates) on an in-memory sqlite copy of the
    order_lines / platform_daily_metrics columns it reads, behind the async-session surface."""

    def __init__(self, lines: list[tuple[Any, ...]]) -> None:
        import sqlite3

        sqlite3.register_converter("DATE", lambda b: dt.date.fromisoformat(b.decode()))
        sqlite3.register_adapter(dt.date, lambda d: d.isoformat())
        self.db = sqlite3.connect(":memory:", detect_types=sqlite3.PARSE_DECLTYPES)
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            "create table order_lines (shop_id, platform, day DATE, order_ref, status, "
            "paid_at, qty, deal_price)"
        )
        self.db.execute(
            "create table platform_daily_metrics (shop_id, platform, dataset, stream, segment, "
            "order_type, day DATE, gmv, orders, visitors, clicks)"
        )
        self.db.executemany("insert into order_lines values (?,?,?,?,?,?,?,?)", lines)

    async def execute(self, stmt: Any, params: dict[str, Any]) -> Any:
        rows = self.db.execute(str(stmt), {k: str(v) if k == "s" else v for k, v in params.items()})
        out = [  # sqlite loses the DATE type through min()/max(): turn the iso strings back
            {
                k: dt.date.fromisoformat(v) if k in ("first_day", "last_day") else v
                for k, v in r.items()
            }
            for r in (dict(r) for r in rows.fetchall())
        ]

        class _R:
            def mappings(self_inner) -> Any:
                class _M(list):
                    def one(self_m) -> Any:
                        return self_m[0]

                return _M(out)

        return _R()


def _rule(lines: list[tuple[Any, ...]]) -> dict[str, Any]:
    import asyncio

    day = dt.date(2026, 12, 10)
    sess = _SqliteSession([("shop", "tiktok", day, *ln) for ln in lines])
    win = live.Window(day, day)
    shop: Any = "shop"
    return asyncio.run(live.gmv_rule_rows(cast(Any, sess), shop, "tiktok", win))


PAID = "2026-12-10T01:00:00"


def test_a_cancelled_before_payment_line_is_not_in_the_reference() -> None:
    got = _rule([("o1", "completed", PAID, 1, 100), ("o2", "cancelled", None, 1, 70)])
    assert (got["rule_gmv"], got["rule_orders"]) == (Decimal(100), Decimal(1))


def test_a_paid_then_cancelled_line_is_in_the_reference() -> None:
    got = _rule([("o1", "completed", PAID, 1, 100), ("o2", "cancelled", PAID, 2, 70)])
    assert (got["rule_gmv"], got["rule_orders"]) == (Decimal(240), Decimal(2))


def test_a_refund_status_and_a_zero_qty_line_stay_out_of_the_reference() -> None:
    got = _rule([
        ("o1", "completed", PAID, 1, 100), ("o2", "returned", PAID, 1, 50),
        ("o3", "completed", PAID, 0, 30),
    ])  # fmt: skip
    assert (got["rule_gmv"], got["rule_orders"]) == (Decimal(100), Decimal(1))


def test_a_real_gap_fails_and_never_says_the_lines_do_not_cover_the_window() -> None:
    ref = _tiktok_ref(stored=125, recount=125)  # lines consistent, the analytics say 157
    checks = live.compare(_tiktok_api(157), ref)
    for metric in ("orders", "gmv"):
        got = _status(checks, metric)
        assert got.status == live.MISMATCH
        assert "do not cover" not in got.cause
        assert got.cause.startswith("basis: platform day figure (TikTok analytics)")


def test_the_documented_definitions_do_not_fail_but_one_more_order_does() -> None:
    # 3 orders cancelled before payment + 1 for the day boundary = 4 tolerated
    ref = _tiktok_ref(stored=125, recount=125, cancelled_unpaid=3)
    assert live.tolerated_orders(Decimal(3)) == 4
    assert _status(live.compare(_tiktok_api(129), ref), "orders").status == live.OK
    assert _status(live.compare(_tiktok_api(129), ref), "gmv").status == live.OK
    assert _status(live.compare(_tiktok_api(130), ref), "orders").status == live.MISMATCH


def test_a_shop_with_platform_totals_keeps_the_exact_rule() -> None:
    win = live.Window(dt.date(2026, 12, 1), dt.date(2026, 12, 7))
    ref = live.reference_from_rows(
        {"gmv": 700_000, "orders": 7, "days": 7},
        {"line_orders": 7, "recount_orders": 7, "line_days": 7, "days": 7},
        win,
    )
    assert ref["tolerated_orders"] is None and not ref["lines_basis"]
    assert _status(live.compare(_tiktok_api(8, 800_000), ref), "orders").status == live.MISMATCH


def test_partial_coverage_message_is_kept_when_the_lines_really_do_not_cover() -> None:
    win = live.Window(dt.date(2026, 12, 1), dt.date(2026, 12, 7))
    ref = live.reference_from_rows(
        {"gmv": 300_000, "orders": 3, "days": 3},
        {"line_orders": 1, "line_days": 2, "days": 7},
        win,
    )
    cause = live.likely_cause("orders", "count", Decimal(9), Decimal(3), ref)
    assert "do not cover the window" in cause


def test_the_tolerance_is_one_sided() -> None:
    # 3 cancelled before payment: the API may be up to 3 + 1 above, only 1 below the recount
    ref = _tiktok_ref(stored=125, recount=125, cancelled_unpaid=3)
    for api_orders, status in ((129, live.OK), (130, live.MISMATCH), (124, live.OK),
                               (123, live.MISMATCH)):  # fmt: skip
        checks = live.compare(_tiktok_api(api_orders), ref)
        assert _status(checks, "orders").status == status, api_orders
        assert _status(checks, "gmv").status == status, api_orders


def test_a_shopee_shop_with_zero_platform_days_stays_on_the_exact_rule() -> None:
    win = live.Window(dt.date(2026, 12, 1), dt.date(2026, 12, 7))
    daily = {"line_gmv": 12_500_000, "line_orders": 125, "recount_orders": 125,
             "cancelled_unpaid_orders": 3, "line_days": 7, "days": 7}  # fmt: skip
    ref = live.reference_from_rows({"gmv": None, "orders": None, "days": 0}, daily, win, "shopee")
    assert not ref["lines_basis"] and ref["tolerated_orders"] is None
    assert _status(live.compare(_tiktok_api(126), ref), "orders").status == live.MISMATCH


# ---------------------------------------------------------------------------- B8 A14
def _aov_api(gmv: str, orders: int, aov: str) -> dict[str, Decimal | None]:
    return {"gmv": Decimal(gmv), "orders": Decimal(orders), "aov": Decimal(aov)}


def test_aov_passes_when_gmv_and_orders_pass_even_off_by_rounding() -> None:
    win = live.Window(dt.date(2026, 12, 1), dt.date(2026, 12, 7))
    ref = live.reference_from_rows(
        {"gmv": 1_000_001, "orders": 7, "days": 7}, {"line_days": 7, "days": 7}, win
    )
    # gmv 1 đ under, orders equal: the API's AOV is 142857 (reference 142857.28...), 0.28 apart
    checks = live.compare(_aov_api("1000000", 7, "142857"), ref)
    assert {c.metric: c.status for c in checks if c.metric in ("gmv", "orders", "aov")} == {
        "gmv": live.OK, "orders": live.OK, "aov": live.OK,
    }  # fmt: skip


def test_aov_follows_a_failing_gmv() -> None:
    win = live.Window(dt.date(2026, 12, 1), dt.date(2026, 12, 7))
    ref = live.reference_from_rows(
        {"gmv": 1_000_000, "orders": 10, "days": 7}, {"line_days": 7, "days": 7}, win
    )
    got = {c.metric: c for c in live.compare(_aov_api("1100000", 10, "110000"), ref)}
    assert got["gmv"].status == live.MISMATCH and got["aov"].status == live.MISMATCH


def test_aov_band_uses_the_lines_band_for_a_tiktok_shop() -> None:
    win = live.Window(dt.date(2026, 12, 1), dt.date(2026, 12, 7))
    daily = {"line_gmv": 12_500_000, "line_orders": 125, "recount_orders": 125,
             "cancelled_unpaid_orders": 3, "line_days": 7, "days": 7}  # fmt: skip
    ref = live.reference_from_rows({"gmv": None, "orders": None, "days": 0}, daily, win, "tiktok")
    api = _aov_api("12900000", 129, str(Decimal(12_900_000) / 129))
    got = {c.metric: c.status for c in live.compare(api, ref)}
    assert got["orders"] == live.OK and got["gmv"] == live.OK and got["aov"] == live.OK


def test_one_missing_sc_day_compares_per_day_not_the_whole_window_as_lines() -> None:
    win = live.Window(dt.date(2026, 12, 1), dt.date(2026, 12, 7))
    plat = {"gmv": 600_000, "orders": 6, "days": 6}  # Seller Centre totals for 6 of 7 days
    daily = {
        "line_gmv": 1_050_000, "line_orders": 11, "line_days": 7, "days": 7,  # lines differ from SC
        "missing_line_gmv": 100_000, "missing_line_orders": 1, "missing_line_days": 1,
    }  # fmt: skip
    ref = live.reference_from_rows(plat, daily, win, "shopee")
    assert (ref["gmv"], ref["orders"], ref["fallback"]) == (Decimal(700_000), Decimal(7), True)
    got = {c.metric: c.status for c in live.compare(_aov_api("700000", 7, "100000"), ref)}
    assert got["gmv"] == live.FALLBACK and got["orders"] == live.FALLBACK
    assert got["aov"] == live.FALLBACK
    # the whole-window line sums (the old swap) are NOT what the API must show
    bad = {c.metric: c.status for c in live.compare(_aov_api("1050000", 11, "95454.5"), ref)}
    assert bad["gmv"] == live.MISMATCH


def test_missing_day_without_lines_keeps_the_coverage_rule() -> None:
    win = live.Window(dt.date(2026, 12, 1), dt.date(2026, 12, 7))
    plat = {"gmv": 600_000, "orders": 6, "days": 5}
    daily = {"line_days": 5, "days": 7, "missing_line_gmv": 0, "missing_line_orders": 0,
             "missing_line_days": 0}  # fmt: skip
    ref = live.reference_from_rows(plat, daily, win, "shopee")
    assert not ref["per_day_fallback"] and not ref["fallback"]


# ---------------------------------------------------------------------------- B8 A13 (screen walk)
SECRET_PW = "pw-Zq93-secret-value"
SECRET_EMAIL = "walker.sample@example.invalid"


def _screen_home(v: dict[str, Any], *, browser: bool, playwright_body: str) -> Path:
    """A fake ~/live-screen: a `@playwright/test` module that knows (or not) its Chromium, and a
    fake `playwright` binary that runs `playwright_body` (bash) in the run folder."""
    home = v["home"]
    # the release folder deploy.sh makes for the sha: the real spec files are what gets copied
    short = _git(home / "Juli-AI-v2", "rev-parse", "--short", v["sha"])
    rel = home / "releases" / short
    (rel / "fasttrack" / "bin").mkdir(parents=True)
    (rel / "fasttrack" / "bin" / "live_check.py").write_text("")
    shutil.copytree(REPO / "apps/demo/e2e/live", rel / "apps/demo/e2e/live")
    (home / "juli-live-check.env").write_text(
        f"LIVE_SCREEN_EMAIL={SECRET_EMAIL}\nLIVE_SCREEN_PASSWORD={SECRET_PW}\n"
    )
    (home / "live-checks" / TAG).mkdir(parents=True, exist_ok=True)
    (home / "live-checks" / TAG / "api.json").write_text("{}")
    pw = home / "live-screen"
    mod = pw / "node_modules" / "@playwright" / "test"
    mod.mkdir(parents=True)
    exe = pw / "chromium-bin"
    if browser:
        exe.write_text("")
    (mod / "index.js").write_text(
        f"exports.chromium = {{ executablePath: () => {json.dumps(str(exe))} }};\n"
    )
    binp = pw / "node_modules" / ".bin"
    binp.mkdir(parents=True)
    (binp / "playwright").write_text(f"#!/bin/bash\n{playwright_body}\n")
    (binp / "playwright").chmod(0o755)
    return pw


def _node_env(v: dict[str, Any]) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    v["env"]["PATH"] = f"{Path(node).parent}:{v['env']['PATH']}"


def test_screen_walk_writes_the_module_type_next_to_the_copied_spec(vps: dict[str, Any]) -> None:
    _node_env(vps)
    summary = f"SCREEN_WALK tag={TAG} screens=5 mismatches=0 failed=0"
    pw = _screen_home(
        vps,
        browser=True,
        # the fake playwright checks what Node would need, then writes the summary
        playwright_body=(
            'test "$(cat package.json)" = \'{"type":"module"}\' || { echo no-esm >&2; exit 3; }\n'
            "test -f screen-walk.spec.ts || exit 4\n"
            f'echo "{summary}" >"$LIVE_SCREEN_OUT_DIR/screen-summary.txt"'
        ),
    )
    r = _vps(vps, "screen")
    # b9: api.json has no sandbox shop here, so one walk and the note
    assert (r.returncode, r.stdout) == (0, summary + " shops=1 sandbox=no-shop\n"), r.stderr
    assert json.loads((pw / "run" / "package.json").read_text()) == {"type": "module"}


def test_screen_walk_without_the_browser_says_no_browser(vps: dict[str, Any]) -> None:
    _node_env(vps)
    _screen_home(vps, browser=False, playwright_body="exit 1")
    r = _vps(vps, "screen")
    assert (r.returncode, r.stdout) == (2, f"SCREEN_WALK tag={TAG} error=no-browser\n")


def test_screen_walk_failure_prints_the_last_error_line_never_the_login(
    vps: dict[str, Any],
) -> None:
    _node_env(vps)
    _screen_home(
        vps,
        browser=True,
        playwright_body=(
            'echo "starting"\n'
            'echo "Error: expected ${LIVE_SCREEN_PASSWORD} for ${LIVE_SCREEN_EMAIL}" >&2\n'
            'echo "ReferenceError: exports is not defined in ES module scope"\n'
            'echo "  at file (run/x.ts:1)"\nexit 1'
        ),
    )
    r = _vps(vps, "screen")
    assert r.returncode == 2
    assert r.stdout.count("\n") == 1
    assert r.stdout.startswith(f"SCREEN_WALK tag={TAG} error=exit1 last-error=")
    assert "exports is not defined in ES module scope" in r.stdout
    out_all = r.stdout + r.stderr
    assert SECRET_PW not in out_all and SECRET_EMAIL not in out_all
    # the redaction also holds when the secret is in the LAST error line
    _screen_home_fail = vps["home"] / "live-screen" / "node_modules" / ".bin" / "playwright"
    _screen_home_fail.write_text(
        '#!/bin/bash\necho "Error: bad ${LIVE_SCREEN_PASSWORD} here" >&2\nexit 1\n'
    )
    r = _vps(vps, "screen")
    assert "***" in r.stdout and SECRET_PW not in r.stdout + r.stderr


def test_screen_walk_failure_redacts_url_encoded_and_json_escaped_copies(
    vps: dict[str, Any],
) -> None:
    """B9: the login also leaks as %XX (either hex case) in a URL and as \\" \\/ \\u0026 in JSON."""
    _node_env(vps)
    pw_raw = 'p@s/"&< !*()'
    email = "a+b@x.invalid"
    forms = [
        # encodeURIComponent keeps ! * ( ) raw and writes a space as %20; form encoding uses +
        quote(pw_raw, safe="!*()"),
        quote_plus(pw_raw, safe="*"),
        quote_plus(email, safe="*"),
        _json_inner(pw_raw).replace("u003c", "u003C"),
        pw_raw,
        email,
        quote(pw_raw, safe=""),
        quote(email, safe=""),
        re.sub(r"%[0-9A-F]{2}", lambda m: m.group().lower(), quote(pw_raw, safe="")),
        _json_inner(pw_raw),
        _json_inner(email),
    ]
    line = "Error: goto " + " ".join(f"v{i}={f}" for i, f in enumerate(forms))
    _screen_home(vps, browser=True, playwright_body=f"printf '%s\\n' '{line}' >&2\nexit 1")
    (vps["home"] / "juli-live-check.env").write_text(
        f"LIVE_SCREEN_EMAIL={email}\nLIVE_SCREEN_PASSWORD={pw_raw}\n"
    )
    r = _vps(vps, "screen")
    out = r.stdout + r.stderr
    assert r.returncode == 2 and r.stdout.count("\n") == 1
    assert "last-error=" in r.stdout and "***" in r.stdout
    for form in forms:
        assert form not in out, form
    assert "%40" not in out and "%2f" not in out.lower() and "u0026" not in out


def _json_inner(text: str) -> str:
    """The text as a JSON encoder that also escapes slashes and <>& would write it."""
    inner = json.dumps(text)[1:-1].replace("/", "\\/")
    for ch, esc in (("<", "u003c"), (">", "u003e"), ("&", "u0026")):
        inner = inner.replace(ch, "\\" + esc)
    return inner


def test_screen_walk_failure_without_any_error_line_keeps_the_bare_exit(
    vps: dict[str, Any],
) -> None:
    _node_env(vps)
    _screen_home(vps, browser=True, playwright_body="echo quiet\nexit 1")
    r = _vps(vps, "screen")
    assert (r.returncode, r.stdout) == (2, f"SCREEN_WALK tag={TAG} error=exit1\n")


def test_the_spec_waits_for_hydration_checks_both_fields_and_retries_once() -> None:
    spec = (REPO / "apps/demo/e2e/live/screen-walk.spec.ts").read_text()
    body = spec[spec.index("async function waitForHydration") : spec.index('test("screen walk')]
    assert "__reactProps$" in body and "waitForFunction" in body
    assert body.count("toHaveValue") == 2
    assert body.index("toHaveValue") < body.index(".click()")
    assert body.count("fillAndSubmit(page)") == 2  # the first try and the one retry
    assert 'getByRole("alert")' in body and "waitForURL(LEFT_AUTH)" in body


def test_the_playwright_pin_is_exact_in_the_script_doc() -> None:
    head = (REPO / "infra/scripts/live-check-vps.sh").read_text()[:6000]
    assert "--save-exact @playwright/test@1.61.1" in head
    assert "error=no-browser" in head


# ---------------------------------------------------------------------------- b9: sandbox walk
#: the sandbox shop = the TikTok-side shop of the reviewer (test) account, safe to read and write
SANDBOX_PW = "sandbox-Pw-9f3"  # fabricated
SANDBOX_EMAIL = "sandbox-reviewer@example.invalid"  # fabricated
API_TWO = {
    "window": {"start": "2026-12-01", "end": "2026-12-07"},
    "shops": [
        {"label": "sample 0f0e0d0c (shopee)", "skipped": False, "values": {}},
        {"label": "real 1a1b1c1d (tiktok)", "skipped": False, "values": {}},
        {"label": "sandbox 2a2b2c2d (tiktok)", "skipped": False, "values": {}},
    ],
}
#: the fake playwright: one summary per walk (by LIVE_SCREEN_KIND), and the login each walk got
_PER_KIND = (
    'echo "$LIVE_SCREEN_KIND $LIVE_SCREEN_EMAIL" >>"$HOME/walks.txt"\n'
    'if [ "$LIVE_SCREEN_KIND" = sandbox ]; then S="screens=5 mismatches=1 failed=0"; '
    'else S="screens=5 mismatches=0 failed=0"; fi\n'
    'echo "SCREEN_WALK tag=$LIVE_SCREEN_TAG $S" >"$LIVE_SCREEN_OUT_DIR/screen-summary.txt"\n'
    '[ "$LIVE_SCREEN_KIND" = sandbox ] && exit 1\nexit 0'
)


def _api_two(v: dict[str, Any], api: dict[str, Any] = API_TWO) -> None:
    (v["home"] / "live-checks" / TAG / "api.json").write_text(json.dumps(api, indent=2))


def test_live_mode_includes_the_sandbox_shop(vps: dict[str, Any]) -> None:
    home = vps["home"]
    (home / ".juli-prod-ro.dsn").write_text("postgresql://ro@example.invalid/db\n")
    (home / "juli-live-check.env").write_text("LIVE_SCREEN_EMAIL=a\n")
    _fake_live_py(
        vps, f"echo 'LIVE_CHECK tag={TAG} shops=3 metrics=24 new=0 pre_existing=0 unverifiable=4'\n"
    )
    assert _vps(vps).returncode == 0
    args = (home / "args.txt").read_text().split()
    assert args[:3] == ["fasttrack/bin/live_check.py", "--all-shops", "--include-sandbox"]


def test_screen_walk_walks_the_sandbox_shop_with_its_own_login_and_sums_the_counts(
    vps: dict[str, Any],
) -> None:
    _node_env(vps)
    _screen_home(vps, browser=True, playwright_body=_PER_KIND)
    _api_two(vps)
    env = vps["home"] / "juli-live-check.env"
    env.write_text(
        env.read_text()
        + f"LIVE_SCREEN_SANDBOX_EMAIL={SANDBOX_EMAIL}\nLIVE_SCREEN_SANDBOX_PASSWORD={SANDBOX_PW}\n"
    )
    r = _vps(vps, "screen")
    assert (r.returncode, r.stdout) == (
        1, f"SCREEN_WALK tag={TAG} screens=10 mismatches=1 failed=0 shops=2\n"
    ), r.stderr  # fmt: skip
    walks = (vps["home"] / "walks.txt").read_text().splitlines()
    assert walks == [f"sample {SECRET_EMAIL}", f"sandbox {SANDBOX_EMAIL}"]
    assert (vps["home"] / "live-checks" / TAG / "sandbox" / "screen-summary.txt").is_file()
    assert state.parse_screen_line(r.stdout) == {
        "tag": TAG, "screens": 10, "mismatches": 1, "failed": 0, "shops": 2,
    }  # fmt: skip


def test_screen_walk_sandbox_falls_back_to_the_sample_login(vps: dict[str, Any]) -> None:
    """The reviewer account holds both pins (sample Shopee, sandbox TikTok): one login is enough."""
    _node_env(vps)
    _screen_home(vps, browser=True, playwright_body=_PER_KIND)
    _api_two(vps)
    r = _vps(vps, "screen")
    assert r.stdout == f"SCREEN_WALK tag={TAG} screens=10 mismatches=1 failed=0 shops=2\n"
    walks = (vps["home"] / "walks.txt").read_text().splitlines()
    assert walks == [f"sample {SECRET_EMAIL}", f"sandbox {SECRET_EMAIL}"]


def test_screen_walk_without_a_sandbox_shop_says_so_and_walks_the_sample_only(
    vps: dict[str, Any],
) -> None:
    _node_env(vps)
    _screen_home(vps, browser=True, playwright_body=_PER_KIND)
    _api_two(vps, {**API_TWO, "shops": API_TWO["shops"][:2]})
    r = _vps(vps, "screen")
    assert (r.returncode, r.stdout) == (
        0, f"SCREEN_WALK tag={TAG} screens=5 mismatches=0 failed=0 shops=1 sandbox=no-shop\n"
    )  # fmt: skip
    assert (vps["home"] / "walks.txt").read_text().splitlines() == [f"sample {SECRET_EMAIL}"]


def test_screen_walk_sandbox_crash_counts_as_failed_and_never_prints_its_login(
    vps: dict[str, Any],
) -> None:
    _node_env(vps)
    body = (
        'if [ "$LIVE_SCREEN_KIND" = sandbox ]; then '
        'echo "Error: login ${LIVE_SCREEN_PASSWORD} for ${LIVE_SCREEN_EMAIL}" >&2; exit 1; fi\n'
        'echo "SCREEN_WALK tag=$LIVE_SCREEN_TAG screens=5 mismatches=0 failed=0" '
        '>"$LIVE_SCREEN_OUT_DIR/screen-summary.txt"'
    )
    _screen_home(vps, browser=True, playwright_body=body)
    _api_two(vps)
    env = vps["home"] / "juli-live-check.env"
    env.write_text(
        env.read_text()
        + f"LIVE_SCREEN_SANDBOX_EMAIL={SANDBOX_EMAIL}\nLIVE_SCREEN_SANDBOX_PASSWORD={SANDBOX_PW}\n"
    )
    r = _vps(vps, "screen")
    assert r.returncode == 1 and r.stdout.count("\n") == 1
    assert r.stdout.startswith(
        f"SCREEN_WALK tag={TAG} screens=5 mismatches=0 failed=1 shops=2 sandbox=exit1 "
        "sandbox-last-error="
    ), r.stdout
    out = r.stdout + r.stderr
    assert "***" in r.stdout
    assert SANDBOX_PW not in out and SANDBOX_EMAIL not in out


def test_screen_line_parses_with_and_without_shops() -> None:
    line = f"SCREEN_WALK tag={TAG} screens=10 mismatches=0 failed=0 shops=2 sandbox=no-shop"
    assert state.parse_screen_line(line) == {
        "tag": TAG, "screens": 10, "mismatches": 0, "failed": 0, "shops": 2,
    }  # fmt: skip


def test_sandbox_switch_selectors_exist_in_the_demo_source() -> None:
    sb = SCREENS["sandbox"]
    header = (SRC / "components" / "app-shell" / "shop-header.tsx").read_text()
    copy = (SRC / "lib" / "reviewer" / "copy.ts").read_text()
    platform = (SRC / "lib" / "shop-platform.ts").read_text()
    assert f'data-testid="{sb["switch_testid"]}"' in header
    assert "`Menu shop ${name}`" in header and sb["menu_button"] == "Menu shop"
    assert f'className="{sb["platform_line"].lstrip(".")}"' in header
    assert f'REVIEWER_SANDBOX_SHOP_LABEL = "{sb["switch_text"]}' in copy
    assert f'tiktok: "{sb["platform_label"]["tiktok"]}"' in platform
    assert f'shopee: "{sb["platform_label"]["shopee"]}"' in platform


def test_the_spec_picks_the_shop_by_kind_and_switches_to_the_sandbox_pin() -> None:
    spec = (REPO / "apps/demo/e2e/live/screen-walk.spec.ts").read_text()
    assert 'process.env.LIVE_SCREEN_KIND ?? "sample"' in spec
    assert "label.startsWith(`${kind} `)" in spec
    assert "async function ensurePlatform" in spec
    assert spec.index("await signIn(page)") < spec.index("await ensurePlatform(")


# ---------------------------------------------------------------------------- b10 tc-pipeline
def test_screen_walk_that_stops_early_still_prints_counts_and_the_step(
    vps: dict[str, Any],
) -> None:
    """B9-screen-walk-1-failed: the batch-8 walk died before its summary (`error=exit1
    last-error="1 failed"`). The spec now writes counts plus a fixed step word on every stop."""
    _node_env(vps)
    body = (
        'echo "SCREEN_WALK tag=$LIVE_SCREEN_TAG screens=0 mismatches=0 failed=1 stopped=sign-in" '
        '>"$LIVE_SCREEN_OUT_DIR/screen-summary.txt"\nexit 1'
    )
    _screen_home(vps, browser=True, playwright_body=body)
    r = _vps(vps, "screen")
    assert (r.returncode, r.stdout) == (
        1,
        f"SCREEN_WALK tag={TAG} screens=0 mismatches=0 failed=1 shops=1 stopped=sign-in "
        "sandbox=no-shop\n",
    )
    assert state.parse_screen_line(r.stdout)["failed"] == 1


def test_sandbox_walk_stop_word_is_prefixed(vps: dict[str, Any]) -> None:
    _node_env(vps)
    body = (
        'if [ "$LIVE_SCREEN_KIND" = sandbox ]; then X="screens=0 mismatches=0 failed=1 '
        'stopped=switch"; else X="screens=5 mismatches=0 failed=0"; fi\n'
        'echo "SCREEN_WALK tag=$LIVE_SCREEN_TAG $X" >"$LIVE_SCREEN_OUT_DIR/screen-summary.txt"\n'
        '[ "$LIVE_SCREEN_KIND" = sandbox ] && exit 1\nexit 0'
    )
    _screen_home(vps, browser=True, playwright_body=body)
    _api_two(vps)
    r = _vps(vps, "screen")
    assert (r.returncode, r.stdout) == (
        1,
        f"SCREEN_WALK tag={TAG} screens=5 mismatches=0 failed=1 shops=2 sandbox-stopped=switch\n",
    )


def test_last_error_prefers_the_real_error_over_playwrights_count_line(
    vps: dict[str, Any],
) -> None:
    _node_env(vps)
    body = (
        'echo "    Error: page.waitForURL: Timeout 30000ms exceeded."\n'
        'echo "  1 failed"\necho "    [chromium] screen walk"\nexit 1'
    )
    _screen_home(vps, browser=True, playwright_body=body)
    r = _vps(vps, "screen")
    assert r.returncode == 2
    assert 'last-error="Error: page.waitForURL: Timeout 30000ms exceeded."' in r.stdout


def test_non_ascii_login_is_redacted_in_its_url_encoded_form(vps: dict[str, Any]) -> None:
    """B9-t4-redact-nonascii: url_encode sign-extended bytes >= 0x80 (%FFFFFFFFFFFFFFC3)."""
    _node_env(vps)
    pw_raw = "mật-khẩu-é"  # fabricated
    forms = [quote(pw_raw, safe=""), quote(pw_raw, safe="").lower(), quote_plus(pw_raw)]
    line = "Error: goto " + " ".join(forms)
    _screen_home(vps, browser=True, playwright_body=f"printf '%s\\n' '{line}' >&2\nexit 1")
    (vps["home"] / "juli-live-check.env").write_text(
        f"LIVE_SCREEN_EMAIL={SECRET_EMAIL}\nLIVE_SCREEN_PASSWORD={pw_raw}\n"
    )
    r = _vps(vps, "screen")
    assert r.returncode == 2 and "***" in r.stdout
    for form in forms:
        assert form not in r.stdout + r.stderr, form
    assert "%C3" not in r.stdout.upper()


def test_the_spec_writes_a_summary_on_every_early_stop() -> None:
    spec = (REPO / "apps/demo/e2e/live/screen-walk.spec.ts").read_text()
    for word in ('"no-shop"', '"sign-in"', '"switch"'):
        assert f"stopped = {word}" in spec, word
    assert "stopped=${stopped}" in spec
    body = spec[spec.index('test("screen walk') :]
    assert body.count("await signIn(page);") == 1
    assert "try {\n    await signIn(page);" in body  # a sign-in error still writes the summary


def test_b10_live_line_carries_the_vps_disk() -> None:
    base = f"LIVE_CHECK tag={TAG} shops=4 metrics=24 new=0 pre_existing=0 unverifiable=4"
    assert "disk" not in (state.parse_live_line(base) or {})
    assert (state.parse_live_line(base + " disk=44% ignored=LIVE_CHECK_SHOPS") or {})["disk"] == 44


def test_live_line_parses_with_and_without_the_real_count() -> None:
    """GAP-live-check-real-shop: old VPS lines (no real=) and new ones both parse."""
    base = f"LIVE_CHECK tag={TAG} shops=4 metrics=24 new=0 pre_existing=0 unverifiable=4"
    old = state.parse_live_line(base + " disk=44%") or {}
    assert old["metrics"] == 24 and old["disk"] == 44 and "real" not in old
    new = state.parse_live_line(base + " real=2 disk=44%") or {}
    assert new["real"] == 2 and new["disk"] == 44 and new["new"] == 0
    err = f"x\nLIVE_CHECK tag={TAG} error=no-real-shop-comparable\n"
    assert state.parse_live_line(err) is None
    assert state.parse_live_error(err) == "no-real-shop-comparable"
    assert state.parse_live_error(base) is None


def test_b10_live_result_below_the_disk_alert_adds_no_item(repo: dict) -> None:
    args = ["live-result", TAG, "--new", "0", "--pre", "0", "--metrics", "16", "--run-id", "2"]
    assert state.main([*args, "--disk", "44"]) == 0
    st = _st()
    assert not [i for i in st["items"] if i["id"].startswith("DISK-")]
    assert next(t for t in st["tags"] if t["tag"] == TAG)["live"]["disk"] == 44


def test_b10_live_result_at_the_disk_alert_adds_one_critical_item(repo: dict) -> None:
    args = ["live-result", TAG, "--new", "0", "--pre", "0", "--metrics", "16", "--run-id", "2"]
    assert state.main([*args, "--disk", "91"]) == 0
    state.main([*args, "--disk", "91"])
    disk = [i for i in _st()["items"] if i["id"] == "DISK-20261208T1200Z"]
    assert [(i["severity"], i["track"], i["status"]) for i in disk] == [
        ("critical", "c-infra", "todo")
    ]


def test_d490_a_tiktok_lines_headline_is_ok_not_fallback_and_shopee_keeps_fallback() -> None:
    """D490: the paid order lines are the TikTok headline basis, so GMV / đơn / AOV compare as OK
    (never FALLBACK); a Shopee shop on the same ``lines`` rule basis stays FALLBACK."""
    win = live.Window(dt.date(2026, 12, 10), dt.date(2026, 12, 16))
    daily = {
        "line_gmv": 87_214_342, "line_orders": 275, "recount_orders": 306, "line_days": 7,
        "days": 7, "cancelled_unpaid_orders": 18,
        "rule_gmv": 96_124_709, "rule_orders": 306, "rule_basis": "lines",
    }  # fmt: skip
    api = _aov_api("96124709", 306, str(Decimal(96_124_709) / 306))
    tt = live.reference_from_rows({"gmv": None, "orders": None, "days": 0}, daily, win, "tiktok")
    assert tt["fallback"] is False
    got = {
        c.metric: c.status for c in live.compare(api, tt) if c.metric in ("gmv", "orders", "aov")
    }
    assert got == {"gmv": live.OK, "orders": live.OK, "aov": live.OK}
    sp = live.reference_from_rows({"gmv": 1, "orders": 1, "days": 0}, daily, win, "shopee")
    assert sp["fallback"] is True


def test_lc_screenwalk_empty_zero_a_skipped_shop_accepts_0_or_a_dash() -> None:
    """LC-screenwalk-empty-zero (batch-1217 t2): a shop the API check skipped (no data) has no
    reference value; its headline tiles show the empty state, 0 or a dash, and both are right.
    A shop that was compared keeps the strict rule (null only equals null)."""
    spec = (REPO / "apps/demo/e2e/live/screen-walk.spec.ts").read_text("utf-8")
    assert (
        "const emptyState = shop.skipped === true && want === null && "
        "(shown.value === null || shown.value === 0);"
    ) in spec
    assert "emptyState ||" in spec
    assert "shown.value === null || want === null ? shown.value === want" in spec
