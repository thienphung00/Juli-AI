"""Batch 1211 TBA-D1 (D430): migration 153, the TikTok Business API tables.

- the revision id fits alembic (<= 32), chains on 152, the tree keeps ONE head; literal SQL only;
- three tenant-direct tables with RLS on ``shop_id = app_current_shop_id()`` and juli_app
  SELECT / INSERT (no UPDATE until code updates a row); ``campaign_metrics_daily`` gains
  ``roas_target``, ``currency``,
  ``source`` (NULL = the Connector, ``api`` = the Business API) and NO ``ad_type`` CHECK;
- the refresh beat and its enumerator read ``tiktok_credentials`` only, never the grants table;
- on Postgres (``fasttrack/bin/pg-test.sh``): an advertiser grant stores with refresh and expiry
  NULL, tokens encrypted; shop B cannot read or write shop A's grant, link or campaign; the
  enumerator never returns a grant; a campaign row written without ``source`` keeps it NULL."""

from __future__ import annotations

import importlib.util
import re
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from tests.support.postgres import owner_sync_engine, requires_postgres

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "backend/src/juli_backend"
VERSIONS = SRC / "database/migrations/versions"
MIGRATION = VERSIONS / "153_tba_business_tables.py"
NEW_TABLES = ("tiktok_business_grants", "tiktok_ads_links", "tiktok_ads_campaigns")
#: fixed literal counts, one per new table (never built from input)
_COUNT = {
    "tiktok_business_grants": "SELECT count(*) FROM public.tiktok_business_grants",
    "tiktok_ads_links": "SELECT count(*) FROM public.tiktok_ads_links",
    "tiktok_ads_campaigns": "SELECT count(*) FROM public.tiktok_ads_campaigns",
}

#: a Python f-string opener (``f"`` / ``f'``)
F_STRING = re.compile(r"(?<![\w'])f[\"']")


def _module():
    spec = importlib.util.spec_from_file_location("m153", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _body(fn: str) -> str:
    return MIGRATION.read_text("utf-8").split(f"def {fn}")[1].split("\ndef ")[0]


def _flat(sql: str) -> str:
    return " ".join(sql.split())


def test_153_fits_alembic_chains_on_152_and_the_tree_keeps_one_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module()
    assert mig.revision == "153_tba_business_tables" and len(mig.revision) <= 32
    assert mig.down_revision == "152_b10_shop_identity_lock"
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {r.revision for r in script.walk_revisions()}


def test_the_sql_is_literal():
    assert not F_STRING.search(MIGRATION.read_text("utf-8"))


@pytest.mark.parametrize("table", NEW_TABLES)
def test_each_new_table_has_rls_by_shop_and_a_juli_app_grant_without_delete(table):
    up = _flat(_body("upgrade"))
    assert f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY" in up
    for verb in ("SELECT", "INSERT", "UPDATE"):
        assert f"CREATE POLICY {table}_{verb.lower()}_public ON public.{table} FOR {verb}" in up
    assert f"GRANT SELECT, INSERT ON public.{table} TO juli_app;" in up
    assert f"UPDATE ON public.{table} TO juli_app" not in up
    assert "DELETE" not in up
    assert "FORCE ROW LEVEL SECURITY" not in up
    down = _flat(_body("downgrade"))
    assert f"REVOKE ALL ON public.{table} FROM juli_app;" in down
    assert f'op.drop_table("{table}")' in down


@pytest.mark.parametrize("table", NEW_TABLES)
def test_each_new_table_is_classified_tenant_direct(table):
    from juli_backend.database.tenant_scoped_tables import TABLE_CLASSIFICATION_MAP

    assert TABLE_CLASSIFICATION_MAP[("public", table)] == "tenant_direct"


def test_campaign_metrics_daily_gets_no_ad_type_check_it_carries_shopee_types():
    up = _body("upgrade")
    assert "ck_tiktok_ads_campaigns_ad_type" in up
    assert "campaign_metrics_daily_ad_type" not in up


def test_the_orm_matches_the_migration_columns():
    from juli_backend.models.shopee_metrics import CampaignMetricsDaily
    from juli_backend.models.tiktok_business import TikTokBusinessGrant

    grant = TikTokBusinessGrant.__table__.c
    assert grant.refresh_token.nullable and grant.token_expires_at.nullable
    assert not grant.access_token.nullable
    cmd = CampaignMetricsDaily.__table__.c
    assert {"roas_target", "currency", "source"} <= set(cmd.keys())
    assert cmd.source.nullable


def test_the_refresh_beat_and_its_enumerators_never_read_the_grants_table():
    """credential_refresh_beat refreshes through the Shop app endpoint: it must never see a
    Business grant. Its reads go through tiktok_credentials only (DESIGN.md section 3)."""
    readers = [
        SRC / "workers/tasks/credential_refresh_beat.py",
        VERSIONS / "051_fleet_enumeration_functions.py",
        VERSIONS / "061_credential_owner_enumeration.py",
        SRC / "repositories/tiktok_credentials.py",
    ]
    for path in readers:
        body = path.read_text("utf-8")
        assert "tiktok_business_grants" not in body, path.name
        assert "TikTokBusinessGrant" not in body, path.name


# ------------------------------------------------------------------------------- repository


async def test_the_repo_seals_tokens_and_stores_an_advertiser_with_no_refresh_or_expiry(
    monkeypatch,
):
    from cryptography.fernet import Fernet

    from juli_backend.database import token_crypto
    from juli_backend.repositories.tiktok_business import TikTokBusinessGrantRepo

    monkeypatch.setenv("TIKTOK_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())

    added = []

    class _Session:
        def add(self, entity):
            added.append(entity)

        async def flush(self):
            # what the flush wrote is the sealed value, read before _open swaps it
            added.append(("flushed_access", added[0].access_token))

    grant = await TikTokBusinessGrantRepo(_Session()).add_advertiser(uuid.uuid4(), "plain-adv")
    sealed = added[1][1]
    assert sealed != "plain-adv"
    assert token_crypto.decrypt_token(sealed) == "plain-adv"
    assert grant.access_token == "plain-adv"
    assert grant.kind == "advertiser"
    assert grant.refresh_token is None
    assert grant.token_expires_at is None and grant.refresh_token_expires_at is None


# ------------------------------------------------------------------------------- Postgres


@pytest.fixture
def conn() -> Iterator[Connection]:
    """One owner transaction, rolled back at the end: the shared database keeps no row."""
    with owner_sync_engine() as engine, engine.connect() as connection:
        outer = connection.begin()
        try:
            yield connection
        finally:
            outer.rollback()


def _shop(conn: Connection) -> uuid.UUID:
    user_id, shop_id = uuid.uuid4(), uuid.uuid4()
    conn.execute(text("INSERT INTO public.users (id, phone) VALUES (:id, NULL)"), {"id": user_id})
    conn.execute(
        text(
            "INSERT INTO public.shops (id, user_id, shop_name, platform, kind) "
            "VALUES (:id, :u, 'tba 153 test', 'tiktok', 'real')"
        ),
        {"id": shop_id, "u": user_id},
    )
    return shop_id


def _grant(conn: Connection, shop_id: uuid.UUID, kind: str = "advertiser") -> uuid.UUID:
    grant_id = uuid.uuid4()
    holder = kind == "account_holder"
    conn.execute(
        text(
            "INSERT INTO public.tiktok_business_grants "
            "(id, shop_id, kind, access_token, refresh_token, token_expires_at, open_id) "
            "VALUES (:id, :s, :k, 'sealed-a', :r, :exp, :o)"
        ),
        {
            "id": grant_id,
            "s": shop_id,
            "k": kind,
            "r": "sealed-r" if holder else None,
            "exp": None,
            "o": "open-1" if holder else None,
        },
    )
    if holder:
        conn.execute(
            text(
                "UPDATE public.tiktok_business_grants "
                "SET token_expires_at = now() + interval '1 hour' WHERE id = :id"
            ),
            {"id": grant_id},
        )
    return grant_id


def _link_and_campaign(conn: Connection, shop_id: uuid.UUID, grant_id: uuid.UUID) -> None:
    conn.execute(
        text(
            "INSERT INTO public.tiktok_ads_links (id, shop_id, grant_id, advertiser_id, linked_by) "
            "VALUES (:id, :s, :g, 'adv-1', 'auto')"
        ),
        {"id": uuid.uuid4(), "s": shop_id, "g": grant_id},
    )
    conn.execute(
        text(
            "INSERT INTO public.tiktok_ads_campaigns "
            "(id, shop_id, grant_id, advertiser_id, campaign_id, ad_type) "
            "VALUES (:id, :s, :g, 'adv-1', 'cmp-1', 'gmv_max_product')"
        ),
        {"id": uuid.uuid4(), "s": shop_id, "g": grant_id},
    )


def _as_app(conn: Connection, shop: uuid.UUID) -> None:
    conn.execute(text("SET LOCAL ROLE juli_app"))
    conn.execute(text("SELECT set_config('app.current_shop_id', :s, true)"), {"s": str(shop)})


@requires_postgres
def test_pg_an_advertiser_grant_stores_with_refresh_and_expiry_null(conn):
    shop = _shop(conn)
    grant = _grant(conn, shop)
    row = conn.execute(
        text(
            "SELECT kind, refresh_token, token_expires_at, refresh_token_expires_at, status "
            "FROM public.tiktok_business_grants WHERE id = :id"
        ),
        {"id": grant},
    ).one()
    assert tuple(row) == ("advertiser", None, None, None, "active")


@requires_postgres
def test_pg_an_account_holder_grant_needs_an_open_id(conn):
    shop = _shop(conn)
    with pytest.raises(DBAPIError) as excinfo, conn.begin_nested():
        conn.execute(
            text(
                "INSERT INTO public.tiktok_business_grants (id, shop_id, kind, access_token) "
                "VALUES (:id, :s, 'account_holder', 'sealed-a')"
            ),
            {"id": uuid.uuid4(), "s": shop},
        )
    assert "ck_tiktok_business_grants_holder_open_id" in str(excinfo.value)


@requires_postgres
@pytest.mark.parametrize("table", NEW_TABLES)
def test_pg_shop_b_cannot_read_shop_a_rows(conn, table):
    shop_a, shop_b = _shop(conn), _shop(conn)
    _link_and_campaign(conn, shop_a, _grant(conn, shop_a))
    with conn.begin_nested():
        _as_app(conn, shop_b)
        seen_b = conn.execute(text(_COUNT[table])).scalar_one()
        conn.execute(text("RESET ROLE"))
    with conn.begin_nested():
        _as_app(conn, shop_a)
        seen_a = conn.execute(text(_COUNT[table])).scalar_one()
        conn.execute(text("RESET ROLE"))
    assert (seen_a, seen_b) == (1, 0)


@requires_postgres
def test_pg_shop_b_cannot_write_a_grant_for_shop_a(conn):
    shop_a, shop_b = _shop(conn), _shop(conn)
    with pytest.raises(DBAPIError) as excinfo, conn.begin_nested():
        _as_app(conn, shop_b)
        conn.execute(
            text(
                "INSERT INTO public.tiktok_business_grants (id, shop_id, kind, access_token) "
                "VALUES (:id, :s, 'advertiser', 'sealed-a')"
            ),
            {"id": uuid.uuid4(), "s": shop_a},
        )
    assert "row-level security" in str(excinfo.value)


@requires_postgres
def test_pg_the_refresh_enumerator_never_returns_a_business_grant(conn):
    shop = _shop(conn)
    grants = {_grant(conn, shop), _grant(conn, shop, "account_holder")}
    rows = conn.execute(
        text(
            "SELECT out_credential_id FROM public.enumerate_expiring_credentials("
            "CAST(now() + interval '400 days' AS timestamp))"
        )
    ).all()
    assert not grants & {r[0] for r in rows}


@requires_postgres
def test_pg_a_campaign_row_written_without_source_keeps_it_null_and_only_api_is_allowed(conn):
    shop = _shop(conn)
    # platform is NOT NULL since migration 164 (SAPI-161); the row still has no source
    conn.execute(
        text(
            "INSERT INTO public.campaign_metrics_daily "
            "(id, shop_id, day, campaign_id, ad_type, derivation_version, platform) "
            "VALUES (:id, :s, DATE '2026-12-01', 'c-1', 'ads_auto_bid', 'v1', 'shopee')"
        ),
        {"id": uuid.uuid4(), "s": shop},
    )
    source = conn.execute(
        text("SELECT source FROM public.campaign_metrics_daily WHERE shop_id = :s"), {"s": shop}
    ).scalar_one()
    assert source is None
    with pytest.raises(DBAPIError) as excinfo, conn.begin_nested():
        conn.execute(
            text(
                "UPDATE public.campaign_metrics_daily SET source = 'connector' WHERE shop_id = :s"
            ),
            {"s": shop},
        )
    assert "ck_campaign_metrics_daily_source" in str(excinfo.value)
