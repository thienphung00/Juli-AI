"""B5: a Postgres guard on the ``bottleneck_engine`` switch row (D861)

Revision ID: 174_b5_engine_switch_trigger
Revises: 170_g4_agent_tables
Create Date: 2027-01-02

One trigger function and one trigger on ``shop_rules``; no row is moved or rewritten (the
additive gate refuses a data step, and no switch row exists at deploy).

``BEFORE INSERT OR UPDATE ... FOR EACH ROW`` refuses, with SQLSTATE 42501, a write whose NEW row has
``rule_key = 'bottleneck_engine'`` (for an UPDATE also when the OLD row has it) unless the
transaction carries ``juli.bottleneck_engine_writer = 'on'``. Only
``services.shop_rules.rules.set_bottleneck_engine`` sets that flag (``set_config(..., true)``, so
it is transaction-local) and it clears it again right after its own flush. It catches raw SQL,
``INSERT ... ON CONFLICT DO UPDATE`` (the BEFORE INSERT event fires first) and an UPDATE that
turns another rule into the switch. DELETE is not guarded: it can only turn a shop OFF (the
sample-shop wipe, a shop's erasure).

The one unflagged UPDATE allowed on a switch row is the privacy erasure of migration 094:
``SET set_by_user_id = NULL`` and nothing else. Every other column is compared whole-row
(``value`` is ``json``, which has no equality operator, so it is compared as ``jsonb``;
``IS DISTINCT FROM`` keeps NULLs safe), so an erasure that also changes ``value`` is refused.

The limit: this is a plain trigger (not ``ENABLE ALWAYS``). A superuser, a restore with
``--disable-triggers`` or ``session_replication_role = replica`` bypasses it, and a session that
sets the flag itself passes it; it is a tripwire for code paths and raw SQL, not a defence
against a hostile database role.

``downgrade`` drops the trigger and the function.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "174_b5_engine_switch_trigger"
down_revision: str | None = "170_g4_agent_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FLAG = "juli.bottleneck_engine_writer"
KEY = "bottleneck_engine"
FN = "public.shop_rules_guard_bottleneck_engine()"
TRIGGER = "shop_rules_guard_bottleneck_engine"


def upgrade() -> None:
    op.execute(f"""
    CREATE OR REPLACE FUNCTION {FN}
    RETURNS trigger
    LANGUAGE plpgsql VOLATILE SET search_path = pg_catalog, public
    AS $fn$
    BEGIN
        IF NOT (
            NEW.rule_key = '{KEY}' OR (TG_OP = 'UPDATE' AND OLD.rule_key = '{KEY}')
        ) THEN
            RETURN NEW;
        END IF;
        IF coalesce(current_setting('{FLAG}', true), '') = 'on' THEN
            RETURN NEW;
        END IF;
        -- the 094 privacy erasure: set_by_user_id -> NULL and no other change
        IF TG_OP = 'UPDATE'
           AND NEW.set_by_user_id IS NULL AND OLD.set_by_user_id IS NOT NULL
           AND (NEW.id, NEW.shop_id, NEW.rule_key, NEW.scope_ref, NEW.value::jsonb,
                NEW.set_by, NEW.set_at)
               IS NOT DISTINCT FROM
               (OLD.id, OLD.shop_id, OLD.rule_key, OLD.scope_ref, OLD.value::jsonb,
                OLD.set_by, OLD.set_at)
        THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'shop_rules.{KEY} is the owner''s switch: only the Ops writer sets it'
            USING ERRCODE = '42501';
    END
    $fn$;
    """)  # nosec B608 - fixed module constants
    op.execute(
        f"CREATE TRIGGER {TRIGGER} BEFORE INSERT OR UPDATE ON public.shop_rules "
        f"FOR EACH ROW EXECUTE FUNCTION {FN}"
    )  # nosec B608 - fixed module constants


def downgrade() -> None:
    op.execute(f"DROP TRIGGER IF EXISTS {TRIGGER} ON public.shop_rules")
    op.execute(f"DROP FUNCTION IF EXISTS {FN}")
