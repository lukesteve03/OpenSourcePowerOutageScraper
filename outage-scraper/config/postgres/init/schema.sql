-- outage-scraper/config/postgres/init/schema.sql
-- PowerOutageScraper DB schema (idempotent)


-- =========================
-- PIPELINE TABLE
-- =========================

CREATE TABLE IF NOT EXISTS pipeline_runs (
  ts timestamptz PRIMARY KEY,
  duration_seconds double precision,
  scrape_status text,
  scrape_exit_code int
);


-- =========================
-- OUTAGE SNAPSHOT TABLES
-- =========================

-- US-level rollups from run_meta.json (global_totals)
CREATE TABLE IF NOT EXISTS outage_runs (
  ts timestamptz PRIMARY KEY,
  run_started_at timestamptz,
  run_finished_at timestamptz,
  duration_seconds double precision,
  schema_version text,

  clients_total int,
  clients_ok int,
  clients_failed int,

  total_customers_out bigint,
  total_customers_served bigint
);

CREATE INDEX IF NOT EXISTS idx_outage_runs_ts
  ON outage_runs (ts);

-- Per-client snapshot from client_summary.json
CREATE TABLE IF NOT EXISTS client_outages (
  ts timestamptz NOT NULL,
  client_id text NOT NULL,
  backend text,
  utility text,
  region text,

  outage_events int,
  customers_out bigint,
  customers_served bigint,

  error text,
  customers_served_source text,

  PRIMARY KEY (ts, client_id)
);

CREATE INDEX IF NOT EXISTS idx_client_outages_ts
  ON client_outages (ts);

CREATE INDEX IF NOT EXISTS idx_client_outages_region
  ON client_outages (region);

CREATE INDEX IF NOT EXISTS idx_client_outages_backend
  ON client_outages (backend);

CREATE INDEX IF NOT EXISTS idx_client_outages_client_ts
  ON client_outages (client_id, ts);

-- Per-state snapshot from state_totals.json
CREATE TABLE IF NOT EXISTS state_outages (
  ts timestamptz NOT NULL,
  state text NOT NULL,

  customers_out bigint,
  customers_served_reported bigint,
  customers_served_from_counties bigint,
  served_discrepancy bigint,

  county_served_rows_present int,
  county_rows_total int,
  county_served_completeness_percent double precision,

  PRIMARY KEY (ts, state)
);

CREATE INDEX IF NOT EXISTS idx_state_outages_ts
  ON state_outages (ts);

CREATE INDEX IF NOT EXISTS idx_state_outages_state
  ON state_outages (state);

CREATE INDEX IF NOT EXISTS idx_state_outages_state_ts
  ON state_outages (state, ts);

-- Per-county snapshot from county_totals.json
CREATE TABLE IF NOT EXISTS county_outages (
  ts timestamptz NOT NULL,
  state text NOT NULL,
  county text NOT NULL,

  customers_out bigint,
  customers_served_from_counties bigint,

  PRIMARY KEY (ts, state, county)
);

CREATE INDEX IF NOT EXISTS idx_county_outages_ts
  ON county_outages (ts);

CREATE INDEX IF NOT EXISTS idx_county_outages_state
  ON county_outages (state);

CREATE INDEX IF NOT EXISTS idx_county_outages_state_ts
  ON county_outages (state, ts);


-- =========================
-- OUTAGE COST TABLES
-- =========================

CREATE TABLE IF NOT EXISTS outage_cost_runs (
  ts timestamptz PRIMARY KEY,

  schema_version text,

  gdp_year_used int,
  population_year int,

  outage_duration_days double precision,
  poet_a double precision,
  poet_b double precision,
  poet_cum_loss_fraction double precision,
  k_gdp double precision,

  coverage_percent double precision,
  reference_total_counties int,
  unique_counties_validated int,
  unique_counties_seen_any int,
  runs_with_county_totals int,

  customers_out_sum bigint,
  customers_served_sum bigint,
  customers_served_sum_used bigint,
  state_served_total_sum_reported bigint,

  ice_cost_rate_usd_per_hour double precision,
  ice_cost_usd_per_day_if_persistent double precision,

  poet_gdp_loss_rate_usd_per_hour double precision,
  poet_gdp_loss_usd_per_day_avg double precision,
  poet_gdp_loss_usd_total_outage double precision,

  summary_json jsonb
);

CREATE INDEX IF NOT EXISTS idx_outage_cost_runs_ts
  ON outage_cost_runs (ts);

CREATE TABLE IF NOT EXISTS county_costs (
  ts timestamptz NOT NULL,
  state text NOT NULL,
  county_norm text NOT NULL,

  county_raw text,
  county_fips text,

  customers_out bigint,
  customers_served_used bigint,
  customers_served_measured bigint,

  customers_served_source text,
  denominator_used text,
  denominator_value bigint,
  affected_frac double precision,

  ice_weighted_usd_per_customer_hour double precision,
  ice_cost_rate_usd_per_hour double precision,
  ice_cost_usd_per_day_if_persistent double precision,

  gdp_annual_usd double precision,
  gdp_loss_rate_usd_per_hour double precision,
  gdp_loss_usd_per_day_if_persistent double precision,
  gdp_loss_usd_total_outage double precision,

  flags text[],
  row_json jsonb,

  PRIMARY KEY (ts, state, county_norm)
);

CREATE INDEX IF NOT EXISTS idx_county_costs_ts
  ON county_costs (ts);

CREATE INDEX IF NOT EXISTS idx_county_costs_state_ts
  ON county_costs (state, ts);

CREATE INDEX IF NOT EXISTS idx_county_costs_state_county_ts
  ON county_costs (state, county_norm, ts);