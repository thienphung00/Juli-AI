"""ETL-B17 A8: raw is kept forever -- no job deletes raw platform payloads.

Raw (glossary "raw / bronze") is the platform answer exactly as it arrived:
``public.ingest_raw_payloads`` and the ``bronze.*_raw_payloads`` tables. The full-history
walk only adds to it; nothing prunes it. This is a ratchet over the source tree:

- no application module issues a DELETE / TRUNCATE (SQL text or SQLAlchemy ``delete()``)
  against a raw table;
- no Celery beat entry is a raw retention job, and the set of retention / purge beats is
  pinned, so a new one is a conscious change of this test;
- the only migration whose SQL deletes raw rows is the sample shop's reload function
  (generated demo data, never a platform's answer).

The account purge (``privacy-account-purge``, the 30-day account deletion the seller asked
for) deletes a deleted account's rows through a generic per-table function; that is an
erasure on request, not retention, and stays outside this rule.
"""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "backend" / "src" / "juli_backend"
MIGRATIONS = SRC / "database" / "migrations" / "versions"

#: Raw tables and their ORM models.
_RAW_MODEL = r"(?:IngestRawPayload|Bronze\w*RawPayload)"
_RAW_TABLE = r"[\w.\"]*raw_payloads"

_SQL_DELETE = re.compile(rf"(?:DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?)\s+{_RAW_TABLE}", re.I)
_ORM_DELETE = re.compile(rf"\bdelete\(\s*{_RAW_MODEL}\b")
_GENERIC_SQL_DELETE = re.compile(r"(?:DELETE\s+FROM|TRUNCATE)", re.I)

#: Migrations allowed to delete raw rows, and why.
_ALLOWED_MIGRATIONS = {
    # The sample shop's nightly reload replaces its own generated payloads.
    "150_b8_sample_shop_reload_fn.py",
}

#: Every beat that deletes rows. A new one must be added here on purpose -- and must not
#: target a raw table.
_DELETING_BEATS = {
    "ops-audit-retention",
    "processed-events-retention",
    "privacy-account-purge",
}
_DELETING_WORDS = ("retention", "purge", "prune", "cleanup", "vacuum", "expire")


def _app_modules() -> list[Path]:
    return [p for p in SRC.rglob("*.py") if "migrations" not in p.parts]


def test_no_application_module_deletes_raw_rows():
    offenders = []
    for path in _app_modules():
        text = path.read_text(encoding="utf-8")
        for pattern in (_SQL_DELETE, _ORM_DELETE):
            for match in pattern.finditer(text):
                offenders.append(f"{path.relative_to(SRC)}: {match.group(0)}")
    assert offenders == [], offenders


def test_only_the_sample_shop_reload_migration_deletes_raw_rows():
    deleting = {
        path.name
        for path in MIGRATIONS.glob("*.py")
        if "raw_payloads" in (text := path.read_text(encoding="utf-8"))
        and _GENERIC_SQL_DELETE.search(text)
    }
    assert deleting <= _ALLOWED_MIGRATIONS, deleting - _ALLOWED_MIGRATIONS


def test_no_beat_is_a_raw_retention_job():
    from juli_backend.workers.celery_app import celery_app

    schedule = celery_app.conf.beat_schedule
    deleting = {
        name
        for name, entry in schedule.items()
        if any(word in f"{name} {entry['task']}".lower() for word in _DELETING_WORDS)
    }
    assert deleting == _DELETING_BEATS
    for name, entry in schedule.items():
        assert "raw" not in f"{name} {entry['task']}".lower(), name


def test_the_ratchet_sees_a_raw_delete():
    """The patterns are not vacuous: they match the shapes a raw purge would take."""
    assert (
        _SQL_DELETE.search("DELETE FROM ingest_raw_payloads WHERE received_at < now()") is not None
    )
    assert _SQL_DELETE.search('TRUNCATE TABLE bronze."order_raw_payloads"') is not None
    assert (
        _ORM_DELETE.search("await session.execute(delete(IngestRawPayload).where(x))") is not None
    )
    assert _ORM_DELETE.search("delete(BronzeOrderRawPayload)") is not None
    assert _SQL_DELETE.search("DELETE FROM processed_events WHERE x") is None
