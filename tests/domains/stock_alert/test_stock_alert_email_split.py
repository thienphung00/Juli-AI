"""Stock alert e-mail split (ETL-M8 rest, D461): the e-mail is ``domains/stock_alert/email/``.

The domain keeps the computation; the e-mail (compose, mail, recipients, links, unsubscribe, the
send flow and the send row) reaches it only through ``domains/stock_alert/facade.py``. The old
paths stay shims of the moved modules (D453).
"""

from __future__ import annotations

import ast
import importlib
import sys
import tomllib
from pathlib import Path

import pytest

from tests.domains.stock_alert.test_stock_alert_job import NOW, FakeMailer, _seed_selling, _shop
from tests.support.forbidden_imports import Violation, check

REPO = Path(__file__).resolve().parents[3]
NEW = "juli_backend.domains.stock_alert"
EMAIL = f"{NEW}.email"
EMAIL_MODULES = ("compose", "job", "links", "mail", "recipients", "unsubscribe")
DOMAIN_ROOT = REPO / "backend/src/juli_backend/domains/stock_alert"
MOVED: dict[str, str] = {
    **{f"juli_backend.services.stock_alert.{m}": f"{EMAIL}.{m}" for m in EMAIL_MODULES},
    "juli_backend.workers.tasks.stock_alert": f"{EMAIL}.task",
}


@pytest.mark.parametrize(("old", "new"), sorted(MOVED.items()))
def test_the_old_path_is_the_moved_email_module(old: str, new: str) -> None:
    moved = importlib.import_module(new)

    assert importlib.import_module(old) is moved
    assert sys.modules[old] is moved
    assert moved.__name__ == new


def test_the_domain_has_no_email_code_left() -> None:
    for name in ("compose", "mail", "recipients", "links", "unsubscribe", "job"):
        assert (DOMAIN_ROOT / "services" / f"{name}.py").exists() is False, name
    assert (DOMAIN_ROOT / "workers").exists() is False


def test_the_domain_outside_email_imports_nothing_of_email_but_the_unsubscribe_route() -> None:
    """The one baseline: the public unsubscribe route verifies the signed link (W3 moves it)."""
    seen: dict[str, set[str]] = {}
    for path in DOMAIN_ROOT.rglob("*.py"):
        rel = path.relative_to(DOMAIN_ROOT).as_posix()
        if rel.startswith("email/"):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            mods = (
                [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else []
            )
            for mod in mods:
                if mod == EMAIL or mod.startswith(EMAIL + "."):
                    seen.setdefault(rel, set()).add(mod)
    assert set(seen) <= {"api/demo_stock_alert.py"}


def test_the_email_contract_holds_and_is_declared() -> None:
    config = REPO / ".importlinter.toml"
    block = tomllib.loads(config.read_text(encoding="utf-8"))["forbidden"]["stock_alert_email"]

    assert block["domain"] == EMAIL
    assert f"{NEW}.facade" in block["allowed"]
    assert check(config, REPO) == []


def test_an_email_import_of_a_domain_internal_is_caught() -> None:
    config = REPO / ".importlinter.toml"
    rel = "backend/src/juli_backend/domains/stock_alert/email/_planted.py"
    found = check(config, REPO, planted={rel: f"from {NEW}.services import data\n"})

    assert Violation("stock_alert_email", "outbound", rel, f"{NEW}.services") in found


def test_the_facade_gives_the_email_what_it_reads() -> None:
    facade = importlib.import_module(f"{NEW}.facade")

    for name in ("day", "settings", "eligibility", "ShopeeStockAlertSend", "KIND_ALERT"):
        assert name in facade.__all__, name


async def test_the_send_flow_computes_through_the_facade(session, monkeypatch):
    """The 07:00 send still fires; its day is computed by the domain's ``day.compute_day``."""
    from juli_backend.domains.stock_alert.email import job
    from juli_backend.domains.stock_alert.services import day

    calls: list[object] = []
    real = day.compute_day

    async def spy(*args, **kwargs):
        calls.append(args[1])
        return await real(*args, **kwargs)

    monkeypatch.setattr(day, "compute_day", spy)
    _, shop = await _shop(session)
    await _seed_selling(session, shop.id, stock=10)
    mailer = FakeMailer()

    run = await job.run_shop(session, shop.id, now=NOW, mailer=mailer)

    assert (run.status, run.kind, run.sent) == ("done", "alert", 1)
    assert calls == [shop.id]
