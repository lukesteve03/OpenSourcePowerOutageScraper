#!/usr/bin/env python3
"""
Backfill script: ingest all historical run data from /data/runs/ into Postgres.

Reads from the standard run directory layout:
  /data/runs/YYYYMMDD/HHMMSSZ/
    ├── run_meta.json           → outage_runs
    ├── client_summary.json     → client_outages
    ├── state_totals.json       → state_outages
    ├── county_totals.json      → county_outages
    ├── outage_cost_summary.json → outage_cost_runs  (may be in run dir or import/)
    └── county_costs.json       → county_costs       (may be in run dir or import/)

All upserts are idempotent (ON CONFLICT DO UPDATE).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

import psycopg

from core.operations.utils import (
    safe_load_json,
    to_float,
    to_float_or_none,
    to_int,
    to_int_or_none,
    to_str,
)


DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
RUNS_ROOT = DATA_DIR / "runs"


# ---------------------------------------------------------------------------
# Postgres
# ---------------------------------------------------------------------------

def _pg_dsn_from_env() -> str:
    host = os.environ.get("PGHOST", "postgres")
    port = os.environ.get("PGPORT", "5432")
    db = os.environ.get("PGDATABASE", "poweroutage")
    user = os.environ.get("PGUSER", "grafana")
    pw = os.environ.get("PGPASSWORD", "grafana")
    return f"host={host} port={port} dbname={db} user={user} password={pw}"


# ---------------------------------------------------------------------------
# Run dir iteration
# ---------------------------------------------------------------------------

def _iter_run_dirs(runs_root: Path) -> Iterable[Path]:
    """/data/runs/YYYYMMDD/HHMMSSZ/"""
    if not runs_root.exists():
        return
    for day in sorted(p for p in runs_root.iterdir() if p.is_dir()):
        for run in sorted(p for p in day.iterdir() if p.is_dir()):
            yield run


def _pick_run_ts(run_meta: Dict[str, Any]) -> Optional[str]:
    """Preferred: run_finished_at, then run_started_at, then generated_at."""
    ts = (
        run_meta.get("run_finished_at")
        or run_meta.get("run_started_at")
        or run_meta.get("generated_at")
    )
    return str(ts) if ts else None


def _find_cost_file(run_dir: Path, filename: str) -> Optional[Path]:
    """
    Cost files may live directly in the run dir (new layout)
    or under run_dir/import/ (legacy layout). Check both.
    """
    direct = run_dir / filename
    if direct.exists():
        return direct
    legacy = run_dir / "import" / filename
    if legacy.exists():
        return legacy
    return None


# ---------------------------------------------------------------------------
# Row builders — outage snapshots
# ---------------------------------------------------------------------------

def _outage_run_row(meta: Dict[str, Any], ts: str) -> Tuple:
    gt = meta.get("global_totals") if isinstance(meta.get("global_totals"), dict) else {}
    return (
        ts,
        meta.get("run_started_at"),
        meta.get("run_finished_at"),
        to_float(meta.get("duration_seconds")),
        to_str(meta.get("schema_version")),
        to_int(meta.get("clients_total")),
        to_int(meta.get("clients_ok")),
        to_int(meta.get("clients_failed")),
        to_int((gt or {}).get("total_customers_out")),
        to_int((gt or {}).get("total_customers_served")),
    )


def _client_outage_rows(run_dir: Path, ts: str) -> Iterable[Tuple]:
    rows = safe_load_json(run_dir / "client_summary.json")
    if not isinstance(rows, list):
        return
    for r in rows:
        if not isinstance(r, dict):
            continue
        cid = to_str(r.get("client_id"))
        if not cid:
            continue
        yield (
            ts, cid,
            r.get("backend"), r.get("utility"), r.get("region"),
            to_int_or_none(r.get("outage_events")),
            to_int_or_none(r.get("total_customers_out")),
            to_int_or_none(r.get("total_customers_served")),
            r.get("error"),
            r.get("customers_served_source"),
        )


def _state_outage_rows(run_dir: Path, ts: str) -> Iterable[Tuple]:
    st = safe_load_json(run_dir / "state_totals.json")
    if not isinstance(st, dict):
        return
    for state, blob in st.items():
        if not isinstance(blob, dict):
            continue
        yield (
            ts, to_str(state),
            to_int(blob.get("total_customers_out")),
            to_int(blob.get("total_customers_served_reported")),
            to_int(blob.get("total_customers_served_from_counties")),
            to_int(blob.get("served_discrepancy")),
            to_int(blob.get("county_served_rows_present")),
            to_int(blob.get("county_rows_total")),
            to_float(blob.get("county_served_completeness_percent")),
        )


def _county_outage_rows(run_dir: Path, ts: str) -> Iterable[Tuple]:
    ct = safe_load_json(run_dir / "county_totals.json")
    if not isinstance(ct, dict):
        return
    for state, counties in ct.items():
        if not isinstance(counties, dict):
            continue
        for county, blob in counties.items():
            if not isinstance(blob, dict):
                continue
            cn = to_str(county)
            if not cn:
                continue
            yield (
                ts, to_str(state), cn,
                to_int(blob.get("total_customers_out")),
                to_int(blob.get("total_customers_served_from_counties")),
            )


# ---------------------------------------------------------------------------
# Row builders — cost data
# ---------------------------------------------------------------------------

def _pick_cost_ts(cost_summary: Dict[str, Any], fallback_ts: Optional[str]) -> Optional[str]:
    ts = cost_summary.get("ts") if isinstance(cost_summary, dict) else None
    return str(ts) if ts else fallback_ts


def _cost_run_row(cost_summary: Dict[str, Any], cost_ts: str) -> Tuple:
    cov = cost_summary.get("coverage") if isinstance(cost_summary.get("coverage"), dict) else {}
    totals = cost_summary.get("totals") if isinstance(cost_summary.get("totals"), dict) else {}
    params = cost_summary.get("params") if isinstance(cost_summary.get("params"), dict) else {}

    return (
        cost_ts,
        cost_summary.get("schema_version"),
        to_int_or_none(cost_summary.get("gdp_year_used")),
        to_int_or_none(cost_summary.get("population_year")),
        to_float_or_none(params.get("outage_duration_days")),
        to_float_or_none(params.get("poet_a")),
        to_float_or_none(params.get("poet_b")),
        to_float_or_none(params.get("poet_cum_loss_fraction")),
        to_float_or_none(params.get("k_gdp")),
        to_float_or_none((cov or {}).get("coverage_percent")),
        to_int_or_none((cov or {}).get("reference_total_counties")),
        to_int_or_none((cov or {}).get("unique_counties_validated")),
        to_int_or_none((cov or {}).get("unique_counties_seen_any")),
        to_int_or_none((cov or {}).get("runs_with_county_totals")),
        to_int_or_none(totals.get("customers_out_sum")),
        to_int_or_none(totals.get("customers_served_sum")),
        to_int_or_none(totals.get("customers_served_sum_used")),
        to_int_or_none(totals.get("state_served_total_sum_reported")),
        to_float_or_none(totals.get("ice_cost_rate_usd_per_hour")),
        to_float_or_none(totals.get("ice_cost_usd_per_day_if_persistent")),
        to_float_or_none(totals.get("poet_gdp_loss_rate_usd_per_hour")),
        to_float_or_none(totals.get("poet_gdp_loss_usd_per_day_avg")),
        to_float_or_none(totals.get("poet_gdp_loss_usd_total_outage")),
        json.dumps(cost_summary),
    )


def _county_cost_rows(county_costs: Dict[str, Any], cost_ts: str) -> Iterable[Tuple]:
    for _, r in county_costs.items():
        if not isinstance(r, dict):
            continue
        state = r.get("state")
        county_norm = r.get("county_name_norm")
        if not state or not county_norm:
            continue

        ice = r.get("ice") if isinstance(r.get("ice"), dict) else {}
        gdp = r.get("gdp") if isinstance(r.get("gdp"), dict) else {}
        flags = r.get("flags")
        flags_arr = [str(x) for x in flags] if isinstance(flags, list) else None

        yield (
            cost_ts, str(state), str(county_norm),
            r.get("county_name_raw"), r.get("county_fips"),
            to_int_or_none(r.get("customers_out")),
            to_int_or_none(r.get("customers_served")),
            to_int_or_none(r.get("customers_served_measured")),
            r.get("customers_served_source"),
            r.get("denominator_used"),
            to_int_or_none(r.get("denominator_value")),
            to_float_or_none(r.get("affected_frac")),
            to_float_or_none(ice.get("weighted_usd_per_customer_hour")),
            to_float_or_none(ice.get("cost_rate_usd_per_hour")),
            to_float_or_none(ice.get("cost_usd_per_day_if_persistent")),
            to_float_or_none(gdp.get("gdp_annual_usd")),
            to_float_or_none(gdp.get("loss_rate_usd_per_hour")),
            to_float_or_none(gdp.get("loss_usd_per_day_if_persistent")),
            to_float_or_none(gdp.get("loss_usd_total_outage")),
            flags_arr,
            json.dumps(r),
        )


# ---------------------------------------------------------------------------
# SQL constants
# ---------------------------------------------------------------------------

_SQL_UPSERT_PIPELINE_RUN = """
INSERT INTO pipeline_runs (ts, duration_seconds, scrape_status, scrape_exit_code)
VALUES (%s, %s, %s, %s)
ON CONFLICT (ts) DO UPDATE SET
  duration_seconds = EXCLUDED.duration_seconds,
  scrape_status = EXCLUDED.scrape_status,
  scrape_exit_code = EXCLUDED.scrape_exit_code;
"""

_SQL_UPSERT_OUTAGE_RUN = """
INSERT INTO outage_runs
  (ts, run_started_at, run_finished_at, duration_seconds, schema_version,
   clients_total, clients_ok, clients_failed,
   total_customers_out, total_customers_served)
VALUES (%s,%s,%s,%s,%s, %s,%s,%s, %s,%s)
ON CONFLICT (ts) DO UPDATE SET
  run_started_at=EXCLUDED.run_started_at,
  run_finished_at=EXCLUDED.run_finished_at,
  duration_seconds=EXCLUDED.duration_seconds,
  schema_version=EXCLUDED.schema_version,
  clients_total=EXCLUDED.clients_total,
  clients_ok=EXCLUDED.clients_ok,
  clients_failed=EXCLUDED.clients_failed,
  total_customers_out=EXCLUDED.total_customers_out,
  total_customers_served=EXCLUDED.total_customers_served;
"""

_SQL_UPSERT_CLIENT_OUTAGE = """
INSERT INTO client_outages
  (ts, client_id, backend, utility, region,
   outage_events, customers_out, customers_served,
   error, customers_served_source)
VALUES (%s,%s,%s,%s,%s, %s,%s,%s, %s,%s)
ON CONFLICT (ts, client_id) DO UPDATE SET
  backend=EXCLUDED.backend, utility=EXCLUDED.utility, region=EXCLUDED.region,
  outage_events=EXCLUDED.outage_events,
  customers_out=EXCLUDED.customers_out,
  customers_served=EXCLUDED.customers_served,
  error=EXCLUDED.error,
  customers_served_source=EXCLUDED.customers_served_source;
"""

_SQL_UPSERT_STATE_OUTAGE = """
INSERT INTO state_outages
  (ts, state, customers_out, customers_served_reported,
   customers_served_from_counties, served_discrepancy,
   county_served_rows_present, county_rows_total,
   county_served_completeness_percent)
VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
ON CONFLICT (ts, state) DO UPDATE SET
  customers_out=EXCLUDED.customers_out,
  customers_served_reported=EXCLUDED.customers_served_reported,
  customers_served_from_counties=EXCLUDED.customers_served_from_counties,
  served_discrepancy=EXCLUDED.served_discrepancy,
  county_served_rows_present=EXCLUDED.county_served_rows_present,
  county_rows_total=EXCLUDED.county_rows_total,
  county_served_completeness_percent=EXCLUDED.county_served_completeness_percent;
"""

_SQL_UPSERT_COUNTY_OUTAGE = """
INSERT INTO county_outages (ts, state, county, customers_out, customers_served_from_counties)
VALUES (%s,%s,%s,%s,%s)
ON CONFLICT (ts, state, county) DO UPDATE SET
  customers_out=EXCLUDED.customers_out,
  customers_served_from_counties=EXCLUDED.customers_served_from_counties;
"""

_SQL_UPSERT_COST_RUN = """
INSERT INTO outage_cost_runs (
  ts, schema_version, gdp_year_used, population_year,
  outage_duration_days, poet_a, poet_b, poet_cum_loss_fraction, k_gdp,
  coverage_percent, reference_total_counties,
  unique_counties_validated, unique_counties_seen_any, runs_with_county_totals,
  customers_out_sum, customers_served_sum,
  customers_served_sum_used, state_served_total_sum_reported,
  ice_cost_rate_usd_per_hour, ice_cost_usd_per_day_if_persistent,
  poet_gdp_loss_rate_usd_per_hour, poet_gdp_loss_usd_per_day_avg,
  poet_gdp_loss_usd_total_outage,
  summary_json
)
VALUES (
  %s,%s,%s,%s, %s,%s,%s,%s, %s,
  %s,%s,%s,%s, %s,
  %s,%s,%s,%s,
  %s,%s, %s,%s,%s,
  %s::jsonb
)
ON CONFLICT (ts) DO UPDATE SET
  schema_version=EXCLUDED.schema_version,
  gdp_year_used=EXCLUDED.gdp_year_used,
  population_year=EXCLUDED.population_year,
  outage_duration_days=EXCLUDED.outage_duration_days,
  poet_a=EXCLUDED.poet_a, poet_b=EXCLUDED.poet_b,
  poet_cum_loss_fraction=EXCLUDED.poet_cum_loss_fraction,
  k_gdp=EXCLUDED.k_gdp,
  coverage_percent=EXCLUDED.coverage_percent,
  reference_total_counties=EXCLUDED.reference_total_counties,
  unique_counties_validated=EXCLUDED.unique_counties_validated,
  unique_counties_seen_any=EXCLUDED.unique_counties_seen_any,
  runs_with_county_totals=EXCLUDED.runs_with_county_totals,
  customers_out_sum=EXCLUDED.customers_out_sum,
  customers_served_sum=EXCLUDED.customers_served_sum,
  customers_served_sum_used=EXCLUDED.customers_served_sum_used,
  state_served_total_sum_reported=EXCLUDED.state_served_total_sum_reported,
  ice_cost_rate_usd_per_hour=EXCLUDED.ice_cost_rate_usd_per_hour,
  ice_cost_usd_per_day_if_persistent=EXCLUDED.ice_cost_usd_per_day_if_persistent,
  poet_gdp_loss_rate_usd_per_hour=EXCLUDED.poet_gdp_loss_rate_usd_per_hour,
  poet_gdp_loss_usd_per_day_avg=EXCLUDED.poet_gdp_loss_usd_per_day_avg,
  poet_gdp_loss_usd_total_outage=EXCLUDED.poet_gdp_loss_usd_total_outage,
  summary_json=EXCLUDED.summary_json;
"""

_SQL_UPSERT_COUNTY_COST = """
INSERT INTO county_costs (
  ts, state, county_norm,
  county_raw, county_fips,
  customers_out, customers_served_used, customers_served_measured,
  customers_served_source,
  denominator_used, denominator_value, affected_frac,
  ice_weighted_usd_per_customer_hour,
  ice_cost_rate_usd_per_hour, ice_cost_usd_per_day_if_persistent,
  gdp_annual_usd,
  gdp_loss_rate_usd_per_hour, gdp_loss_usd_per_day_if_persistent,
  gdp_loss_usd_total_outage,
  flags, row_json
)
VALUES (
  %s,%s,%s, %s,%s, %s,%s,%s, %s,
  %s,%s,%s, %s,%s,%s, %s,%s,%s,%s,
  %s, %s::jsonb
)
ON CONFLICT (ts, state, county_norm) DO UPDATE SET
  county_raw=EXCLUDED.county_raw, county_fips=EXCLUDED.county_fips,
  customers_out=EXCLUDED.customers_out,
  customers_served_used=EXCLUDED.customers_served_used,
  customers_served_measured=EXCLUDED.customers_served_measured,
  customers_served_source=EXCLUDED.customers_served_source,
  denominator_used=EXCLUDED.denominator_used,
  denominator_value=EXCLUDED.denominator_value,
  affected_frac=EXCLUDED.affected_frac,
  ice_weighted_usd_per_customer_hour=EXCLUDED.ice_weighted_usd_per_customer_hour,
  ice_cost_rate_usd_per_hour=EXCLUDED.ice_cost_rate_usd_per_hour,
  ice_cost_usd_per_day_if_persistent=EXCLUDED.ice_cost_usd_per_day_if_persistent,
  gdp_annual_usd=EXCLUDED.gdp_annual_usd,
  gdp_loss_rate_usd_per_hour=EXCLUDED.gdp_loss_rate_usd_per_hour,
  gdp_loss_usd_per_day_if_persistent=EXCLUDED.gdp_loss_usd_per_day_if_persistent,
  gdp_loss_usd_total_outage=EXCLUDED.gdp_loss_usd_total_outage,
  flags=EXCLUDED.flags, row_json=EXCLUDED.row_json;
"""


# ---------------------------------------------------------------------------
# Ingest: outage snapshots from /data/runs/
# ---------------------------------------------------------------------------

def _ingest_outage_data(cur: psycopg.Cursor, runs_root: Path) -> Tuple[int, int, int, int]:
    runs_n = clients_n = states_n = counties_n = 0

    for run_dir in _iter_run_dirs(runs_root):
        meta = safe_load_json(run_dir / "run_meta.json")
        if not isinstance(meta, dict):
            continue
        ts = _pick_run_ts(meta)
        if not ts:
            continue

        # outage_runs
        cur.execute(_SQL_UPSERT_OUTAGE_RUN, _outage_run_row(meta, ts))
        runs_n += 1

        # pipeline_runs (derive from run_meta)
        scrape_exit = to_int(meta.get("clients_failed"))
        scrape_status = "ok" if scrape_exit == 0 else "partial"
        cur.execute(_SQL_UPSERT_PIPELINE_RUN, (
            ts,
            to_float(meta.get("duration_seconds")),
            scrape_status,
            scrape_exit,
        ))

        # client_outages
        rows = list(_client_outage_rows(run_dir, ts))
        if rows:
            cur.executemany(_SQL_UPSERT_CLIENT_OUTAGE, rows)
            clients_n += len(rows)

        # state_outages
        rows = list(_state_outage_rows(run_dir, ts))
        if rows:
            cur.executemany(_SQL_UPSERT_STATE_OUTAGE, rows)
            states_n += len(rows)

        # county_outages
        rows = list(_county_outage_rows(run_dir, ts))
        if rows:
            cur.executemany(_SQL_UPSERT_COUNTY_OUTAGE, rows)
            counties_n += len(rows)

    return runs_n, clients_n, states_n, counties_n


# ---------------------------------------------------------------------------
# Ingest: cost data from /data/runs/
# ---------------------------------------------------------------------------

def _ingest_cost_data(cur: psycopg.Cursor, runs_root: Path) -> Tuple[int, int]:
    runs_n = counties_n = 0

    for run_dir in _iter_run_dirs(runs_root):
        # Find cost files (new layout: in run dir; legacy: in import/ subdir)
        summary_path = _find_cost_file(run_dir, "outage_cost_summary.json")
        costs_path = _find_cost_file(run_dir, "county_costs.json")

        cost_summary = safe_load_json(summary_path) if summary_path else None
        county_costs = safe_load_json(costs_path) if costs_path else None

        # Determine timestamp
        meta = safe_load_json(run_dir / "run_meta.json")
        fallback_ts = _pick_run_ts(meta) if isinstance(meta, dict) else None
        cost_ts = _pick_cost_ts(cost_summary, fallback_ts) if isinstance(cost_summary, dict) else fallback_ts

        if not cost_ts:
            continue

        # outage_cost_runs
        if isinstance(cost_summary, dict):
            cur.execute(_SQL_UPSERT_COST_RUN, _cost_run_row(cost_summary, cost_ts))
            runs_n += 1

        # county_costs
        if isinstance(county_costs, dict):
            rows = list(_county_cost_rows(county_costs, cost_ts))
            if rows:
                cur.executemany(_SQL_UPSERT_COUNTY_COST, rows)
                counties_n += len(rows)

    return runs_n, counties_n


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    dsn = _pg_dsn_from_env()

    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            runs_n, clients_n, states_n, counties_n = _ingest_outage_data(cur, RUNS_ROOT)
            cost_runs_n, county_costs_n = _ingest_cost_data(cur, RUNS_ROOT)
        conn.commit()

    print("Backfill complete.")
    print(f"  outage_runs:    {runs_n}")
    print(f"  client_outages: {clients_n}")
    print(f"  state_outages:  {states_n}")
    print(f"  county_outages: {counties_n}")
    print(f"  cost_runs:      {cost_runs_n}")
    print(f"  county_costs:   {county_costs_n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())