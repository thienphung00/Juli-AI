# Maintenance windows: migrations 134 (canonical tables), 136 (compat views dropped) and 164 (platform NOT NULL)

Three windows, one section each. **Migrations 134 and 136 are applied** (sections kept as the
record of how they ran). **Migration 164** (`164_sapi_cmd_platform_not_null`) is the next one: see
"Migration 164" at the end.

> **Historical, do not re-run.** The 134 steps 4 and 6 query the old `shopee_*` names (step 4
> counts through them; step 6 expects them to be views, `v`). Migration 136 drops those views, so
> on a database at 136 or later these queries fail with `relation does not exist`. The counts
> and checks for the 136 window use the canonical names only.

## After the workers restart: catch up the shop chains (every window below)

Stopping the workers (step 1 of each window) can kill a shop chain mid-run. Its Redis lock
`shop_chain:armed:<shop>:<platform>` (`SET NX`, 1 h TTL) then stays set until it expires. A
Connector post that arrives meanwhile is only queued in `shop_chain:pending:<shop>:<platform>`,
and used to wait for the nightly catch-up. The beat `shop_chain_restart_stranded` (every 10
minutes) now restarts such a shop by itself once its lock has expired, so the rebuild follows
within about 10 minutes of the expiry (up to 1 h after the stop). To rebuild at once instead, after
the "Unpause the workers" step of a window and when the armed locks have expired, run this, as the
owner, from your machine:

```bash
ssh juli-vps "set -a; . /etc/juli/api.env; set +a; /root/releases/current/.venv/bin/python -c \"from juli_backend.jobs.tasks import shop_chain as t; c=t._redis(); rows=[tuple(k.decode().split(':')[2:4]) for k in c.scan_iter('shop_chain:pending:*') if c.llen(k)]; print(*[(s, p, t.start_or_queue(s, p, [], catchup=True) if not c.exists(t.armed_key(s, p)) else 'locked, ttl %s' % c.ttl(t.armed_key(s, p))) for s, p in rows] or ['no pending lists'], sep='\\n')\""
```

It lists every shop with a non-empty pending list. A shop whose armed lock is gone is started as
a catch-up and prints `started`. A shop still locked prints `locked, ttl N` (seconds left): run the
command again after that time. `queued` means a chain took the lock first and will read the
pending list itself, which is fine. `no pending lists` means nothing is waiting. The command
writes nothing to the database; the chain it starts rebuilds the shop's days.

## Migration 134 (historical)

Owner decision 2026-11-18. Migration `134_canonical_tables` renames the seven Shopee fact tables,
renames columns, converts the time columns to `timestamptz` and fills data. The additive-only gate
in `infra/scripts/deploy.sh` (`infra/scripts/migration_additive_gate.py`) refuses it by design. So
the owner applies 134 by hand on the VPS in a short window, and the deploy tag runs afterwards with
nothing pending. The gate then inspects no revision and passes.

**Forward fix only.** After 134 is applied, the old code and the new schema do not match: the old
code uses old column names and naive order times, and `day` is NOT NULL. A code rollback
(`docs/runbooks/rollback-runbook.md`) would therefore run broken code. If something is wrong, fix
it forward with a new commit and a new tag. The migration's downgrade exists for tests and a
supervised emergency, never as part of a rollback.

### Before the window

- Prod is at `135_connector_multi_computer`: batch 1118e (PR #2328, Connector on several
  computers) is deployed and its additive migration 135 applied. 134 revises 135 (chain
  `133 -> 135 -> 134`), so the window applies exactly one revision. If prod is still at 133,
  do not run the window: deploy the 1118e tag first (135 is additive and passes the gate).
- The batch that carries 134 is merged into `fasttrack/optimize-product`, and
  `fasttrack/gate_status.py` prints VALID for its merge sha (the GitHub gate, including the
  Postgres `check` shards, ran `tests/integration/test_t5_canonical_tables_db.py`).
- No other session holds a deploy (`fasttrack/state.py check`).
- The pre-migrate dump of `safe-alembic-upgrade.sh` costs about 210 MB of Supabase egress.

### Steps (VPS, as root)

1. Pause the workers. They write the canonical tables (metrics rebuild, stock alert).

   ```bash
   systemctl stop juli-celery-beat.service juli-celery-worker.service
   systemctl is-active juli-celery-beat.service juli-celery-worker.service
   ```

   Expect `inactive` twice. You cannot pause the Connector from the server. Its posts fail with
   5xx during the window, and it queues 5xx posts and retries them later
   (`apps/connector/src/platforms/shopee/background/connector.ts`). No data is lost.

2. Put the canonical clone on the merged code. `deploy.sh` checks the same clone out at the tag's
   sha anyway.

   ```bash
   git -C /root/Juli-AI-v2 fetch origin fasttrack/optimize-product
   git -C /root/Juli-AI-v2 checkout --detach FETCH_HEAD
   git -C /root/Juli-AI-v2 log -1 --format='%H %s'
   ls /root/Juli-AI-v2/backend/src/juli_backend/database/migrations/versions/134_canonical_tables.py
   ```

   The sha printed must be the one `gate_status.py` called VALID.

3. Load the environment and check the current revision is 135 and the code's head is 134.

   ```bash
   set -a; . /etc/juli/api.env; set +a
   PYTHONPATH=/root/Juli-AI-v2/infra/scripts:/root/Juli-AI-v2/backend/src /root/releases/current/.venv/bin/python /root/Juli-AI-v2/infra/scripts/safe_alembic_helpers.py current-revision
   PYTHONPATH=/root/Juli-AI-v2/infra/scripts:/root/Juli-AI-v2/backend/src /root/releases/current/.venv/bin/python /root/Juli-AI-v2/infra/scripts/safe_alembic_helpers.py head-revision --alembic-ini /root/Juli-AI-v2/alembic.ini
   ```

   Expect `135_connector_multi_computer`, then `134_canonical_tables`. Stop if either differs:
   `133_fleet_draws_real_shops` means 1118e is not deployed (deploy it first, then restart the
   window from step 1); anything else means the chain moved and the batch needs a re-chain.

4. Count the rows before. (Historical: run at 135 only; the old names are gone from 136 on.)

   ```bash
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT 'order_lines', count(*) FROM public.shopee_order_lines UNION ALL SELECT 'order_settlements', count(*) FROM public.shopee_order_income UNION ALL SELECT 'affiliate_lines', count(*) FROM public.shopee_affiliate_lines UNION ALL SELECT 'shop_metrics_daily', count(*) FROM public.shopee_shop_metrics_daily UNION ALL SELECT 'product_metrics_daily', count(*) FROM public.shopee_product_metrics_daily UNION ALL SELECT 'source_metrics_daily', count(*) FROM public.shopee_source_metrics_daily UNION ALL SELECT 'stock_history', count(*) FROM public.shopee_stock_history" | tee /root/t5-counts-before.txt
   ```

5. Upgrade. This takes the pre-migrate dump, applies 134 in one transaction (seconds for a small
   table) and compares the row counts.

   ```bash
   RELEASE_DIR=/root/Juli-AI-v2 VENV_PYTHON=/root/releases/current/.venv/bin/python ALEMBIC_BIN=/root/releases/current/.venv/bin/alembic PYTHONPATH=/root/Juli-AI-v2/backend/src API_ENV_FILE=/etc/juli/api.env /root/Juli-AI-v2/infra/scripts/safe-alembic-upgrade.sh
   ```

   It must end with `safe-alembic-upgrade complete`. It runs the new migration code with the
   current release's interpreter; the T5 batch adds no Python dependency.

6. Check that the head is 134 and the rows are all there. (Historical: the `relkind` query
   expects the old names as views, true only between 134 and 136.)

   ```bash
   PYTHONPATH=/root/Juli-AI-v2/infra/scripts:/root/Juli-AI-v2/backend/src /root/releases/current/.venv/bin/python /root/Juli-AI-v2/infra/scripts/safe_alembic_helpers.py current-revision
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT 'order_lines', count(*) FROM public.order_lines UNION ALL SELECT 'order_settlements', count(*) FROM public.order_settlements UNION ALL SELECT 'affiliate_lines', count(*) FROM public.affiliate_lines UNION ALL SELECT 'shop_metrics_daily', count(*) FROM public.shop_metrics_daily UNION ALL SELECT 'product_metrics_daily', count(*) FROM public.product_metrics_daily UNION ALL SELECT 'source_metrics_daily', count(*) FROM public.source_metrics_daily UNION ALL SELECT 'stock_history', count(*) FROM public.stock_history" | tee /root/t5-counts-after.txt
   diff /root/t5-counts-before.txt /root/t5-counts-after.txt && echo "row counts equal"
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT relname, relkind FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relname IN ('order_lines', 'shopee_order_lines', 'stock_history', 'shopee_stock_history') ORDER BY relname"
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT count(*) FILTER (WHERE day <> (ordered_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date), count(*) FILTER (WHERE status NOT IN ('pending', 'confirmed', 'in_transit', 'delivered', 'cancelled', 'refunded_accepted', 'refunded_not_received', 'returned', 'on_hold')) FROM public.order_lines"
   ```

   Expect `134_canonical_tables`, then "row counts equal". The new names must show `r` and the
   old names `v`, and the last query must return `0|0`.

7. Tag the sha from step 2, from the owner's Mac, with the `deploy` skill's tag step. The skill
   prints the exact `fasttrack/bin/tag-deploy.sh` command for the batch worktree. Watch the run
   with `fasttrack/bin/deploy_watch.py`. In the deploy log, the additive gate must report
   `pending revisions inspected: (none)` and ACCEPTED.

8. Unpause the workers once the deploy is green. The deploy syncs the two units, so this is
   idempotent.

   ```bash
   systemctl start juli-celery-worker.service juli-celery-beat.service
   systemctl is-active juli-celery-worker.service juli-celery-beat.service
   ```

   Expect `active` twice. Then run the LIVE check of the acceptance table: on the sample shop and
   one real shop, compare dashboard GMV, đơn, AOV, ads, profit and both margins with a read-only
   query on the new tables, and check they equal the values from before the window.

   Then, once the armed locks have expired, run the shop-chain catch-up command ("After the
   workers restart" above).

### The old API during the window (between step 5 and the deploy)

The old code keeps serving. After 134 it reaches the canonical tables only through the
`security_invoker` views under the old names. Those views show the NEW column names and aware
times, so on the Shopee screens and ingest endpoints that touch the seven tables:

- reads of `shopee_subsidy`, `ship_shopee_subsidy`, affiliate `model_id` / `order_status` and stock
  `model_id` fail with 5xx;
- order-line and affiliate writes fail (`day` is NOT NULL and the old code does not set it). The
  Connector retries them after the deploy;
- the rest of the app (TikTok, auth, Ops pages that do not read these tables) is unaffected,
  including the 1118e fill-job leases and per-computer Connector state (135's tables are not
  renamed).

Keep the gap between step 5 and step 7 short: tag right after step 6.

### If step 5 fails

`safe-alembic-upgrade.sh` stops before or inside the migration's single transaction, so the
database stays at 135. Restart the workers (step 8 without the tag), leave the clone where it is,
and report the output. Do not tag.

## Migration 136: drop the seven compat views

Owner decision 2026-11-20 (decision #34). `136_drop_t5_compat_views` runs `DROP VIEW IF EXISTS`
on the seven views 134 left under the old names (`shopee_order_lines`, `shopee_order_income`,
`shopee_affiliate_lines`, `shopee_shop_metrics_daily`, `shopee_product_metrics_daily`,
`shopee_source_metrics_daily`, `shopee_stock_history`). It touches no table, row, policy or grant.
The additive gate refuses `DROP VIEW` by design, so 136 runs in a window like 134: the owner
applies it on the VPS, then tags with nothing pending.

The drop is `RESTRICT` (no `CASCADE`) with a 10 s `lock_timeout`: if anything outside the repo
(a saved query, a BI view) depends on a view, or a query holds a lock on one, the migration fails
and the database stays at 140. No code that is deployed reads the old names (audit 2026-11-19), so
the app keeps working during the window. Forward fix only, as for 134: the downgrade recreates
the views, but it is for tests and emergencies, not part of a rollback.

### Before the window

- Prod is at `140_data_layer_facts_opps` (134 and 137–140 applied; 136 was rebuilt on 140 on 2026-11-26).
- The batch that carries 136 is merged into `fasttrack/optimize-product`, and
  `fasttrack/gate_status.py` prints VALID for its merge sha (the GitHub gate ran
  `tests/integration/test_t5_canonical_tables_db.py`, including the 136 down / up test).
- The owner's read-only dependents check on prod found nothing that depends on the seven views.
- No other session holds a deploy (`fasttrack/state.py check`).
- The pre-migrate dump of `safe-alembic-upgrade.sh` costs about 210 MB of Supabase egress.

### Steps (VPS, as root)

1. Pause the workers.

   ```bash
   systemctl stop juli-celery-beat.service juli-celery-worker.service
   systemctl is-active juli-celery-beat.service juli-celery-worker.service
   ```

   Expect `inactive` twice.

2. Put the canonical clone on the merged code.

   ```bash
   git -C /root/Juli-AI-v2 fetch origin fasttrack/optimize-product
   git -C /root/Juli-AI-v2 checkout --detach FETCH_HEAD
   git -C /root/Juli-AI-v2 log -1 --format='%H %s'
   ls /root/Juli-AI-v2/backend/src/juli_backend/database/migrations/versions/136_drop_t5_compat_views.py
   ```

   The sha printed must be the one `gate_status.py` called VALID.

3. Load the environment and check that the current revision is 140 and the code's head is 136.

   ```bash
   set -a; . /etc/juli/api.env; set +a
   PYTHONPATH=/root/Juli-AI-v2/infra/scripts:/root/Juli-AI-v2/backend/src /root/releases/current/.venv/bin/python /root/Juli-AI-v2/infra/scripts/safe_alembic_helpers.py current-revision
   PYTHONPATH=/root/Juli-AI-v2/infra/scripts:/root/Juli-AI-v2/backend/src /root/releases/current/.venv/bin/python /root/Juli-AI-v2/infra/scripts/safe_alembic_helpers.py head-revision --alembic-ini /root/Juli-AI-v2/alembic.ini
   ```

   Expect `140_data_layer_facts_opps`, then `136_drop_t5_compat_views`. Stop if either differs: the
   chain moved and the batch needs a re-chain.

4. Before: count the rows of the seven tables and check that the seven views are there.

   ```bash
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT 'order_lines', count(*) FROM public.order_lines UNION ALL SELECT 'order_settlements', count(*) FROM public.order_settlements UNION ALL SELECT 'affiliate_lines', count(*) FROM public.affiliate_lines UNION ALL SELECT 'shop_metrics_daily', count(*) FROM public.shop_metrics_daily UNION ALL SELECT 'product_metrics_daily', count(*) FROM public.product_metrics_daily UNION ALL SELECT 'source_metrics_daily', count(*) FROM public.source_metrics_daily UNION ALL SELECT 'stock_history', count(*) FROM public.stock_history" | tee /root/t5-136-counts-before.txt
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT relkind, count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relname IN ('shopee_order_lines', 'shopee_order_income', 'shopee_affiliate_lines', 'shopee_shop_metrics_daily', 'shopee_product_metrics_daily', 'shopee_source_metrics_daily', 'shopee_stock_history') GROUP BY relkind"
   ```

   Expect seven count rows, then `v|7`.

5. Upgrade. This takes the pre-migrate dump, applies 136 in one transaction (well under a second)
   and compares the row counts.

   ```bash
   RELEASE_DIR=/root/Juli-AI-v2 VENV_PYTHON=/root/releases/current/.venv/bin/python ALEMBIC_BIN=/root/releases/current/.venv/bin/alembic PYTHONPATH=/root/Juli-AI-v2/backend/src API_ENV_FILE=/etc/juli/api.env /root/Juli-AI-v2/infra/scripts/safe-alembic-upgrade.sh
   ```

   It must end with `safe-alembic-upgrade complete`.

6. After: the head is 136, the views are gone, the tables and their row counts are unchanged.

   ```bash
   PYTHONPATH=/root/Juli-AI-v2/infra/scripts:/root/Juli-AI-v2/backend/src /root/releases/current/.venv/bin/python /root/Juli-AI-v2/infra/scripts/safe_alembic_helpers.py current-revision
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relname IN ('shopee_order_lines', 'shopee_order_income', 'shopee_affiliate_lines', 'shopee_shop_metrics_daily', 'shopee_product_metrics_daily', 'shopee_source_metrics_daily', 'shopee_stock_history')"
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT relkind, count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relname IN ('order_lines', 'order_settlements', 'affiliate_lines', 'shop_metrics_daily', 'product_metrics_daily', 'source_metrics_daily', 'stock_history') GROUP BY relkind"
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT 'order_lines', count(*) FROM public.order_lines UNION ALL SELECT 'order_settlements', count(*) FROM public.order_settlements UNION ALL SELECT 'affiliate_lines', count(*) FROM public.affiliate_lines UNION ALL SELECT 'shop_metrics_daily', count(*) FROM public.shop_metrics_daily UNION ALL SELECT 'product_metrics_daily', count(*) FROM public.product_metrics_daily UNION ALL SELECT 'source_metrics_daily', count(*) FROM public.source_metrics_daily UNION ALL SELECT 'stock_history', count(*) FROM public.stock_history" | tee /root/t5-136-counts-after.txt
   diff /root/t5-136-counts-before.txt /root/t5-136-counts-after.txt && echo "row counts equal"
   ```

   Expect `136_drop_t5_compat_views`, then `0` (no old name left), then `r|7`, then "row counts
   equal". The workers are paused, but the Connector can still post: a count that is higher
   after is new data and fine; a count that is lower is a stop (report it, do not tag).

7. Tag the sha from step 2, from the owner's Mac, with the `deploy` skill's tag step (it prints
   the exact `fasttrack/bin/tag-deploy.sh` command for the batch worktree). Watch the run with
   `fasttrack/bin/deploy_watch.py`. In the deploy log the additive gate must report
   `pending revisions inspected: (none)` and ACCEPTED.

8. Unpause the workers once the deploy is green, and check the app.

   ```bash
   systemctl start juli-celery-worker.service juli-celery-beat.service
   systemctl is-active juli-celery-worker.service juli-celery-beat.service
   curl -sS http://127.0.0.1:8000/health
   curl -sS https://api.app-juli.com/health
   ```

   Expect `active` twice and two healthy responses. Then run the LIVE check: on the sample shop
   and one real shop, the dashboard GMV, đơn, AOV, ads, profit and both margins against a
   read-only query on the canonical tables, same window. They must equal the values from before
   the window (136 changes no data).

   Then, once the armed locks have expired, run the shop-chain catch-up command ("After the
   workers restart" above).

### If step 5 fails

The migration runs in one transaction, so the database stays at 140 with the views in place.
`DependentObjectsStillExist` names the object that depends on a view: report it and do not
remove it without the owner. `LockNotAvailable` means a query held a lock past 10 s: re-run step
5. In both cases restart the workers (step 8 without the tag) and do not tag.

## Migration 164: `campaign_metrics_daily.platform` NOT NULL

Owner decisions D577 (2026-12-22) and D613 (2026-12-23, migration OK and window approved).
`164_sapi_cmd_platform_not_null` sets `public.campaign_metrics_daily.platform` NOT NULL and makes
its two CHECKs (`ck_campaign_metrics_daily_platform`, `ck_campaign_metrics_daily_source_platform`)
`platform IN ('shopee', 'tiktok')`, with no NULL escape. It reads, moves and backfills no row: the
table held 0 rows on prod in the read-only rechecks of 2026-12-21 and 2026-12-23. The additive gate
refuses `SET NOT NULL` by design, so 164 runs in a window like 136: the owner applies it on the
VPS, then tags with nothing pending. 164's parent is 160; the W4 migrations numbered 161-163
re-chain on top of it.

The only writer is the TikTok Business API ads task in the worker (`services/ingest/tiktok_ads.py`,
it always sets `platform`); the Connector does not write this table. Forward fix only: the
downgrade restores the 158 CHECK texts and drops NOT NULL, for tests and emergencies.

### Before the window

- Prod is at `160_revoke_campaigns_update`.
- The batch that carries 164 (`fasttrack/batch-1222-w4-cleanup-2`) is merged into
  `fasttrack/optimize-product`, and `fasttrack/gate_status.py` prints VALID for its merge sha
  (the GitHub gate ran `tests/integration/test_shopee_api_m164_pg.py`, including the 164 down / up
  test).
- `state.py msg` holds are posted to the market, engine and registry sessions, so no other
  batch is labelled or tagged between the merge and step 7 (any deploy in between is refused by
  the gate while 164 is pending).
- The pre-migrate dump of `safe-alembic-upgrade.sh` costs about 210 MB of Supabase egress.

### Steps (VPS, as root)

1. Pause the workers.

   ```bash
   systemctl stop juli-celery-beat.service juli-celery-worker.service
   systemctl is-active juli-celery-beat.service juli-celery-worker.service
   ```

   Expect `inactive` twice.

2. Put the canonical clone on the merged code.

   ```bash
   git -C /root/Juli-AI-v2 fetch origin fasttrack/optimize-product
   git -C /root/Juli-AI-v2 checkout --detach FETCH_HEAD
   git -C /root/Juli-AI-v2 log -1 --format='%H %s'
   ls /root/Juli-AI-v2/backend/src/juli_backend/database/migrations/versions/164_sapi_cmd_platform_not_null.py
   ```

   The sha printed must be the one `gate_status.py` called VALID.

3. Load the environment and check that the current revision is 160 and the code's head is 164.

   ```bash
   set -a; . /etc/juli/api.env; set +a
   PYTHONPATH=/root/Juli-AI-v2/infra/scripts:/root/Juli-AI-v2/backend/src /root/releases/current/.venv/bin/python /root/Juli-AI-v2/infra/scripts/safe_alembic_helpers.py current-revision
   PYTHONPATH=/root/Juli-AI-v2/infra/scripts:/root/Juli-AI-v2/backend/src /root/releases/current/.venv/bin/python /root/Juli-AI-v2/infra/scripts/safe_alembic_helpers.py head-revision --alembic-ini /root/Juli-AI-v2/alembic.ini
   ```

   Expect `160_revoke_campaigns_update`, then `164_sapi_cmd_platform_not_null`. Stop if either
   differs: the chain moved and the batch needs a re-chain.

4. Before: the table has no NULL platform, the column is nullable, the CHECKs are 158's.

   ```bash
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT count(*), count(*) FILTER (WHERE platform IS NULL) FROM public.campaign_metrics_daily"
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT is_nullable FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'campaign_metrics_daily' AND column_name = 'platform'"
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'public.campaign_metrics_daily'::regclass AND conname IN ('ck_campaign_metrics_daily_platform', 'ck_campaign_metrics_daily_source_platform') ORDER BY conname"
   ```

   Expect `0|0` (any second number above 0 is a stop: report it, restart the workers, do not
   run step 5), then `YES`, then the two 158 CHECK texts (`platform IS NULL OR ...` and
   `source IS NULL OR platform IS NOT NULL`).

5. Upgrade. This takes the pre-migrate dump, applies 164 in one transaction (well under a second
   on an empty table) and compares the row counts.

   ```bash
   RELEASE_DIR=/root/Juli-AI-v2 VENV_PYTHON=/root/releases/current/.venv/bin/python ALEMBIC_BIN=/root/releases/current/.venv/bin/alembic PYTHONPATH=/root/Juli-AI-v2/backend/src API_ENV_FILE=/etc/juli/api.env /root/Juli-AI-v2/infra/scripts/safe-alembic-upgrade.sh
   ```

   It must end with `safe-alembic-upgrade complete`.

6. After: the head is 164, the column is NOT NULL, both CHECKs name the two platforms only.

   ```bash
   PYTHONPATH=/root/Juli-AI-v2/infra/scripts:/root/Juli-AI-v2/backend/src /root/releases/current/.venv/bin/python /root/Juli-AI-v2/infra/scripts/safe_alembic_helpers.py current-revision
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT is_nullable FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'campaign_metrics_daily' AND column_name = 'platform'"
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'public.campaign_metrics_daily'::regclass AND conname IN ('ck_campaign_metrics_daily_platform', 'ck_campaign_metrics_daily_source_platform') ORDER BY conname"
   psql "$DATABASE_DIRECT_URL" -At -c "SELECT count(*), count(*) FILTER (WHERE platform IS NULL) FROM public.campaign_metrics_daily"
   ```

   Expect `164_sapi_cmd_platform_not_null`, then `NO`, then both CHECKs naming `shopee` and
   `tiktok` with no `IS NULL` left in either (Postgres prints `platform IN (...)` as an
   `= ANY (ARRAY[...])` form), then the same count as step 4.

7. Tag the sha from step 2, from the owner's Mac, with the `deploy` skill's tag step (it prints
   the exact `fasttrack/bin/tag-deploy.sh` command for the batch worktree). Watch the run with
   `fasttrack/bin/deploy_watch.py`. In the deploy log the additive gate must report
   `pending revisions inspected: (none)` and ACCEPTED.

8. Unpause the workers once the deploy is green, and check the app.

   ```bash
   systemctl start juli-celery-worker.service juli-celery-beat.service
   systemctl is-active juli-celery-worker.service juli-celery-beat.service
   curl -sS http://127.0.0.1:8000/health
   curl -sS https://api.app-juli.com/health
   ```

   Expect `active` twice and two healthy responses. Then run the LIVE check (sample shop and one
   real shop, the deploy's live check): the numbers must equal those from before the window (164
   changes no data). Then lift the `state.py msg` holds.

   Then, once the armed locks have expired, run the shop-chain catch-up command ("After the
   workers restart" above).

### If step 5 fails

The migration runs in one transaction, so the database stays at 160 with the column nullable.
A `NotNullViolation` means a NULL row appeared after step 4: report it, do not backfill without
the owner. In every case restart the workers (step 8 without the tag) and do not tag.
