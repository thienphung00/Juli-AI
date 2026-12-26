# domains/agent_tables (module metrics, level L3)

ETL-G4 (migration 170, D693): the one writer of the five agent day tables Chat reads by key:
`basket_mix_daily`, `order_value_bands_daily`, `product_pairs_daily`, `sales_by_hour_daily`,
`pack_prices_daily` (models: `models/agent_tables.py`).

## Public API
- `compute.AgentLine`: one order line as the tables read it (no buyer data).
- `compute.in_basis`, `compute.channel_of`, `compute.band_floor`: the basis, channel and band
  rules, each in one place. `compute.day_rows(platform, lines)`: one day's rows per table.
- `writer.write_days(session, shop_id, platform, days, lines, *, write=True)`: rewrite the days
  whose rows changed (no commit); `writer.clear_shop`.
- `repository.AgentTablesRepo`: the only code that deletes or inserts these rows.

## Rules
- Product basis (D693 Q3): paid lines, qty > 0, `counts_in_product_sales`. Channel (D693 Q4): the
  line's affiliate flag; TikTok `unknown`. An unknown pack is NULL, never 0 (Q9, D488).
- Day grain: any window is a sum of day rows; ratios are never stored (D500).
- The lines are built in the engine package (`services/shopee_analytics/agent_lines.load_agent_lines`, through the profit engine's
  `to_shop_lines`), so this package imports nothing above L3.
- Read rows and the band helper live in `services/metrics/registry.py` (`AGENT_TABLE_SOURCES`,
  `AGENT_TABLE_METRICS`, `orders_at_or_above`).

## Must not
- Read `order_lines` itself, or import a level above L3 (R3 layers ratchet).
- UPDATE a row (`juli_app` has no UPDATE on these tables): replace the day.
- Add a beat: it runs inside the chain's `windows` step and `scripts/rebuild_agent_tables.py`.
