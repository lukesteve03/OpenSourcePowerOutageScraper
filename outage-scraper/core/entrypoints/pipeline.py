#!/usr/bin/env python3
"""
PowerOutageScraper pipeline orchestrator.

Output layout:
  /data/
  ├── latest/                          ← always overwritten with most recent everything
  │   ├── run_meta.json
  │   ├── client_summary.json
  │   ├── state_totals.json
  │   ├── county_totals.json
  │   ├── outage_cost_summary.json
  │   ├── county_costs.json
  │   └── pipeline.json
  └── runs/                            ← archived per-run, ALL outputs
      └── YYYYMMDD/
          └── HHMMSSZ/
              ├── run_meta.json        ← written by scrape.py
              ├── raw_data_snapshot.json
              ├── client_summary.json
              ├── state_totals.json
              ├── county_totals.json
              ├── outage_cost_summary.json  ← written by cost monitor
              ├── county_costs.json
              └── pipeline.json        ← written by this orchestrator

Pipeline steps:
  1. Scrape  → writes to /data/runs/YYYYMMDD/HHMMSSZ/
  2. Costs   → writes to the SAME run dir
  3. Sync    → copies run dir contents to /data/latest/
  4. Ingest  → upserts everything into Postgres
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from core.operations.utils import (
    to_int_or_none,
    to_float_or_none,
    parse_ts_or_none,
    safe_load_json,
    write_json,
)


# ---------------------------------------------------------------------------
# Paths / config
# ---------------------------------------------------------------------------

APP_DIR = Path(os.environ.get("APP_DIR", "/app"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))

SCRAPER_SCRIPT = os.environ.get("SCRAPER_SCRIPT", "core/entrypoints/scrape.py")
COST_SCRIPT = os.environ.get("COST_SCRIPT", "core/operations/monitor/monitor_costs.py")

RUNS_DIR = DATA_DIR / "runs"
LATEST_DIR = DATA_DIR / "latest"

RUNS_DIR.mkdir(parents=True, exist_ok=True)
LATEST_DIR.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Subprocess runner
# ---------------------------------------------------------------------------

def _run_py(
    script: str,
    *,
    cwd: Path,
    env: Optional[Dict[str, str]] = None,
    args: Optional[list[str]] = None,
) -> Tuple[int, str]:
    """Run a Python script as a subprocess, streaming stdout."""
    cmd = [sys.executable, script] + (args or [])
    merged_env = {**os.environ, **(env or {})}
    merged_env.setdefault("PYTHONPATH", str(cwd))

    p = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=merged_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert p.stdout is not None

    captured: list[str] = []
    for line in p.stdout:
        sys.stdout.write(line)
        captured.append(line)

    rc = p.wait()
    return rc, "".join(captured)


# ---------------------------------------------------------------------------
# Run-dir helpers
# ---------------------------------------------------------------------------

def _pick_latest_run_dir(runs_root: Path) -> Optional[Path]:
    """runs_root layout: /data/runs/YYYYMMDD/HHMMSSZ/"""
    if not runs_root.exists():
        return None
    day_dirs = sorted(p for p in runs_root.iterdir() if p.is_dir())
    if not day_dirs:
        return None
    run_dirs = sorted(p for p in day_dirs[-1].iterdir() if p.is_dir())
    return run_dirs[-1] if run_dirs else None


def _has_run_artifacts(run_dir: Path) -> bool:
    """Heuristic: treat run as real if any core artifacts exist."""
    return any(
        (run_dir / name).exists()
        for name in ("run_meta.json", "client_summary.json", "state_totals.json")
    )


# ---------------------------------------------------------------------------
# Sync: run dir → /data/latest/
# ---------------------------------------------------------------------------

# Files that get synced from the run dir to /data/latest/
_SYNC_FILES = [
    # scrape outputs
    "run_meta.json",
    "client_summary.json",
    "state_totals.json",
    "county_totals.json",
    # cost outputs
    "outage_cost_summary.json",
    "county_costs.json",
    "state_costs.json",
]


def _sync_run_to_latest(run_dir: Path) -> Dict[str, bool]:
    """Copy known output files from run_dir → LATEST_DIR (overwrite)."""
    results: Dict[str, bool] = {}
    for name in _SYNC_FILES:
        src = run_dir / name
        dst = LATEST_DIR / name
        try:
            if src.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(src.read_bytes())
                results[name] = True
            else:
                results[name] = False
        except Exception:
            results[name] = False
    return results


# ---------------------------------------------------------------------------
# Scrape summarization
# ---------------------------------------------------------------------------

def _classify_scrape_exit(rc: int, *, has_artifacts: bool) -> str:
    if rc == 0:
        return "ok"
    if rc == 2 and has_artifacts:
        return "warn"
    return "fatal"


def _summarize_latest_scrape() -> Dict[str, Any]:
    latest = _pick_latest_run_dir(RUNS_DIR)
    if not latest:
        return {"latest_run_path": None, "has_run_artifacts": False}

    summary = safe_load_json(latest / "client_summary.json")
    out: Dict[str, Any] = {
        "latest_run_path": str(latest),
        "has_run_artifacts": _has_run_artifacts(latest),
        "has_client_summary": isinstance(summary, list),
    }
    if isinstance(summary, list):
        out["clients_total_in_summary"] = len(summary)
        out["clients_failed_in_summary"] = sum(
            1 for r in summary if isinstance(r, dict) and r.get("error")
        )
    return out


# ---------------------------------------------------------------------------
# Cost summarization
# ---------------------------------------------------------------------------

def _summarize_cost_outputs(run_dir: Path) -> Dict[str, Any]:
    """Read cost outputs from the run dir (where cost monitor just wrote them)."""
    summary = safe_load_json(run_dir / "outage_cost_summary.json")
    return {
        "run_dir": str(run_dir),
        "has_outage_cost_summary": isinstance(summary, dict),
        "gdp_year_used": summary.get("gdp_year_used") if isinstance(summary, dict) else None,
        "totals": summary.get("totals") if isinstance(summary, dict) else None,
    }


def _pick_cost_snapshot_ts(run_dir: Path) -> Optional[str]:
    """Read cost ts from the run dir's outage_cost_summary.json."""
    summary = safe_load_json(run_dir / "outage_cost_summary.json")
    if isinstance(summary, dict) and summary.get("ts"):
        return str(summary["ts"])
    # Fallback: use run_meta's run_finished_at
    meta = safe_load_json(run_dir / "run_meta.json")
    if isinstance(meta, dict) and meta.get("run_finished_at"):
        return str(meta["run_finished_at"])
    return None


# ---------------------------------------------------------------------------
# Postgres ingest
# ---------------------------------------------------------------------------

def _pg_dsn_from_env() -> str:
    host = os.environ.get("PGHOST", "postgres")
    port = os.environ.get("PGPORT", "5432")
    db = os.environ.get("PGDATABASE", "poweroutage")
    user = os.environ.get("PGUSER", "grafana")
    pw = os.environ.get("PGPASSWORD", "grafana")
    return f"host={host} port={port} dbname={db} user={user} password={pw}"


def _ingest_latest_run_outages(conn: Any, run_dir: Path) -> None:
    """
    Ingest outage snapshot artifacts into:
      outage_runs, client_outages, state_outages, county_outages
    """
    meta = safe_load_json(run_dir / "run_meta.json")
    if not isinstance(meta, dict):
        raise RuntimeError(f"Missing or invalid run_meta.json in {run_dir}")

    ts = meta.get("run_finished_at")
    if not ts:
        raise RuntimeError("run_meta.json missing run_finished_at")

    gt = meta.get("global_totals") if isinstance(meta.get("global_totals"), dict) else {}

    # --- outage_runs ---
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO outage_runs (
              ts, run_started_at, run_finished_at, duration_seconds, schema_version,
              clients_total, clients_ok, clients_failed,
              total_customers_out, total_customers_served
            )
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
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
            """,
            (
                parse_ts_or_none(ts),
                parse_ts_or_none(meta.get("run_started_at")),
                parse_ts_or_none(meta.get("run_finished_at")),
                to_float_or_none(meta.get("duration_seconds")),
                meta.get("schema_version"),
                to_int_or_none(meta.get("clients_total")),
                to_int_or_none(meta.get("clients_ok")),
                to_int_or_none(meta.get("clients_failed")),
                to_int_or_none((gt or {}).get("total_customers_out")),
                to_int_or_none((gt or {}).get("total_customers_served")),
            ),
        )

    # --- client_outages ---
    clients = safe_load_json(run_dir / "client_summary.json")
    if isinstance(clients, list):
        with conn.cursor() as cur:
            for r in clients:
                if not isinstance(r, dict):
                    continue
                cur.execute(
                    """
                    INSERT INTO client_outages (
                      ts, client_id, backend, utility, region,
                      outage_events, customers_out, customers_served,
                      error, customers_served_source
                    )
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (ts, client_id) DO UPDATE SET
                      backend=EXCLUDED.backend,
                      utility=EXCLUDED.utility,
                      region=EXCLUDED.region,
                      outage_events=EXCLUDED.outage_events,
                      customers_out=EXCLUDED.customers_out,
                      customers_served=EXCLUDED.customers_served,
                      error=EXCLUDED.error,
                      customers_served_source=EXCLUDED.customers_served_source;
                    """,
                    (
                        parse_ts_or_none(ts),
                        r.get("client_id"),
                        r.get("backend"),
                        r.get("utility"),
                        r.get("region"),
                        to_int_or_none(r.get("outage_events")),
                        to_int_or_none(r.get("total_customers_out")),
                        to_int_or_none(r.get("total_customers_served")),
                        r.get("error"),
                        r.get("customers_served_source"),
                    ),
                )

    # --- state_outages ---
    states = safe_load_json(run_dir / "state_totals.json")
    if isinstance(states, dict):
        with conn.cursor() as cur:
            for st, r in states.items():
                if not isinstance(r, dict):
                    continue
                cur.execute(
                    """
                    INSERT INTO state_outages (
                      ts, state,
                      customers_out, customers_served_reported,
                      customers_served_from_counties, served_discrepancy,
                      county_served_rows_present, county_rows_total,
                      county_served_completeness_percent
                    )
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (ts, state) DO UPDATE SET
                      customers_out=EXCLUDED.customers_out,
                      customers_served_reported=EXCLUDED.customers_served_reported,
                      customers_served_from_counties=EXCLUDED.customers_served_from_counties,
                      served_discrepancy=EXCLUDED.served_discrepancy,
                      county_served_rows_present=EXCLUDED.county_served_rows_present,
                      county_rows_total=EXCLUDED.county_rows_total,
                      county_served_completeness_percent=EXCLUDED.county_served_completeness_percent;
                    """,
                    (
                        parse_ts_or_none(ts),
                        st,
                        to_int_or_none(r.get("total_customers_out")),
                        to_int_or_none(r.get("total_customers_served_reported")),
                        to_int_or_none(r.get("total_customers_served_from_counties")),
                        to_int_or_none(r.get("served_discrepancy")),
                        to_int_or_none(r.get("county_served_rows_present")),
                        to_int_or_none(r.get("county_rows_total")),
                        to_float_or_none(r.get("county_served_completeness_percent")),
                    ),
                )

    # --- county_outages ---
    counties = safe_load_json(run_dir / "county_totals.json")
    if isinstance(counties, dict):
        with conn.cursor() as cur:
            for st, by_county in counties.items():
                if not isinstance(by_county, dict):
                    continue
                for county, r in by_county.items():
                    if not isinstance(r, dict):
                        continue
                    cur.execute(
                        """
                        INSERT INTO county_outages (
                          ts, state, county,
                          customers_out, customers_served_from_counties
                        )
                        VALUES (%s,%s,%s,%s,%s)
                        ON CONFLICT (ts, state, county) DO UPDATE SET
                          customers_out=EXCLUDED.customers_out,
                          customers_served_from_counties=EXCLUDED.customers_served_from_counties;
                        """,
                        (
                            parse_ts_or_none(ts),
                            st,
                            county,
                            to_int_or_none(r.get("total_customers_out")),
                            to_int_or_none(r.get("total_customers_served_from_counties")),
                        ),
                    )


def _ingest_cost_outputs(conn: Any, run_dir: Path) -> None:
    """Ingest cost summary and county costs into Postgres."""
    cost_ts = _pick_cost_snapshot_ts(run_dir)
    if not cost_ts:
        return

    cost_summary = safe_load_json(run_dir / "outage_cost_summary.json")
    county_costs = safe_load_json(run_dir / "county_costs.json")

    # --- outage_cost_runs ---
    if isinstance(cost_summary, dict):
        cov = cost_summary.get("coverage") if isinstance(cost_summary.get("coverage"), dict) else {}
        totals = cost_summary.get("totals") if isinstance(cost_summary.get("totals"), dict) else {}
        params = cost_summary.get("params") if isinstance(cost_summary.get("params"), dict) else {}

        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO outage_cost_runs (
                  ts, schema_version, gdp_year_used, population_year,
                  outage_duration_days, poet_a, poet_b, poet_cum_loss_fraction,
                  k_gdp,
                  coverage_percent, reference_total_counties,
                  unique_counties_validated, unique_counties_seen_any,
                  runs_with_county_totals,
                  customers_out_sum, customers_served_sum,
                  customers_served_sum_used, state_served_total_sum_reported,
                  ice_cost_rate_usd_per_hour, ice_cost_usd_per_day_if_persistent,
                  poet_gdp_loss_rate_usd_per_hour, poet_gdp_loss_usd_per_day_avg,
                  poet_gdp_loss_usd_total_outage,
                  summary_json
                )
                VALUES (
                  %s,%s,%s,%s,  %s,%s,%s,%s,  %s,
                  %s,%s,%s,%s,  %s,
                  %s,%s,%s,%s,
                  %s,%s,  %s,%s,%s,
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
                """,
                (
                    parse_ts_or_none(cost_ts),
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
                ),
            )

    # --- county_costs ---
    if isinstance(county_costs, dict):
        with conn.cursor() as cur:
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

                cur.execute(
                    """
                    INSERT INTO county_costs (
                      ts, state, county_norm,
                      county_raw, county_fips,
                      customers_out, customers_served_used, customers_served_measured,
                      customers_served_source,
                      denominator_used, denominator_value, affected_frac,
                      ice_weighted_usd_per_customer_hour,
                      ice_cost_rate_usd_per_hour,
                      ice_cost_usd_per_day_if_persistent,
                      gdp_annual_usd,
                      gdp_loss_rate_usd_per_hour,
                      gdp_loss_usd_per_day_if_persistent,
                      gdp_loss_usd_total_outage,
                      flags, row_json
                    )
                    VALUES (
                      %s,%s,%s, %s,%s, %s,%s,%s, %s,
                      %s,%s,%s, %s,%s,%s, %s,%s,%s,%s,
                      %s, %s::jsonb
                    )
                    ON CONFLICT (ts, state, county_norm) DO UPDATE SET
                      county_raw=EXCLUDED.county_raw,
                      county_fips=EXCLUDED.county_fips,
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
                      flags=EXCLUDED.flags,
                      row_json=EXCLUDED.row_json;
                    """,
                    (
                        parse_ts_or_none(cost_ts),
                        str(state),
                        str(county_norm),
                        r.get("county_name_raw"),
                        r.get("county_fips"),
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
                    ),
                )


def _write_to_postgres(pipeline_ts_iso: str, pipeline: Dict[str, Any], run_dir: Path) -> None:
    """
    Ingest all pipeline outputs into Postgres.

    Reads all data from the run_dir (which has both scrape + cost outputs).
    """
    import psycopg  # type: ignore

    scrape_rc = to_int_or_none(pipeline.get("scrape", {}).get("exit_code")) or 0
    scrape_status = "ok" if scrape_rc == 0 else ("partial" if scrape_rc == 2 else "failed")
    duration = to_float_or_none(pipeline.get("duration_seconds")) or 0.0

    dsn = _pg_dsn_from_env()

    with psycopg.connect(dsn) as conn:
        # 1) pipeline_runs
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO pipeline_runs
                  (ts, duration_seconds, scrape_status, scrape_exit_code,
                   health_score, health_status)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (ts) DO UPDATE SET
                  duration_seconds = EXCLUDED.duration_seconds,
                  scrape_status = EXCLUDED.scrape_status,
                  scrape_exit_code = EXCLUDED.scrape_exit_code,
                  health_score = EXCLUDED.health_score,
                  health_status = EXCLUDED.health_status;
                """,
                (pipeline_ts_iso, duration, scrape_status, scrape_rc, 0.0, "ok"),
            )

        # 2) outage snapshots
        if _has_run_artifacts(run_dir):
            _ingest_latest_run_outages(conn, run_dir)

        # 3) cost outputs
        _ingest_cost_outputs(conn, run_dir)

        conn.commit()


# ---------------------------------------------------------------------------
# Summary printer
# ---------------------------------------------------------------------------

def _print_summary(pipeline: Dict[str, Any]) -> None:
    scrape = pipeline.get("scrape", {})
    cost_outputs = pipeline.get("cost_outputs", {})
    totals = cost_outputs.get("totals", {}) if isinstance(cost_outputs, dict) else {}
    duration = pipeline.get("duration_seconds", 0)

    total_out = (totals.get("customers_out_sum") or 0) if isinstance(totals, dict) else 0

    ts_display = (pipeline.get("finished_at") or "")[:19]
    print(f"\nDone: {ts_display} | {duration}s | {total_out:,} out")

    if scrape.get("status") != "ok":
        print(f"  scrape: {scrape.get('status')} (exit {scrape.get('exit_code')})")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    started = datetime.now(timezone.utc)

    pipeline: Dict[str, Any] = {
        "started_at": started.isoformat(),
        "scrape": {},
        "costs": {},
        "cost_outputs": {},
    }

    # ==== 1. SCRAPE ====
    print("\n--- SCRAPE ---")
    rc_scrape, out_scrape = _run_py(SCRAPER_SCRIPT, cwd=APP_DIR)
    pipeline["scrape"] = {"exit_code": rc_scrape, "stdout": out_scrape}
    pipeline["scrape"].update(_summarize_latest_scrape())

    scrape_class = _classify_scrape_exit(
        rc_scrape,
        has_artifacts=bool(pipeline["scrape"].get("has_run_artifacts")),
    )
    pipeline["scrape"]["status"] = scrape_class

    if scrape_class == "warn":
        print("\n[WARN] Some clients failed. Continuing.\n")

    # Find the run dir that scrape.py just created
    run_dir = _pick_latest_run_dir(RUNS_DIR)
    if not run_dir or not _has_run_artifacts(run_dir):
        print("ERROR: No valid run dir found after scrape.")
        return 1

    # ==== 2. COSTS ====
    # Cost monitor writes directly into the same run dir
    print("\n--- COSTS ---")
    snapshot_date_str = run_dir.parent.name  # YYYYMMDD
    date_from_iso = f"{snapshot_date_str[:4]}-{snapshot_date_str[4:6]}-{snapshot_date_str[6:8]}"

    cost_args = [
        "--runs-dir", str(RUNS_DIR),
        "--date-from", date_from_iso,
        "--date-to", date_from_iso,
        "--out-dir", str(run_dir),  # ← write INTO the run dir
    ]

    rc_cost, out_cost = _run_py(
        COST_SCRIPT,
        cwd=APP_DIR,
        args=cost_args,
        env={"DATA_DIR": str(DATA_DIR)},
    )
    pipeline["costs"] = {"exit_code": rc_cost, "stdout": out_cost}
    pipeline["cost_outputs"] = _summarize_cost_outputs(run_dir)

    # ==== 3. SYNC run dir → /data/latest/ ====
    print("\n--- SYNC ---")
    sync_results = _sync_run_to_latest(run_dir)
    synced = sum(1 for v in sync_results.values() if v)
    print(f"Synced {synced}/{len(sync_results)} files to {LATEST_DIR}")
    pipeline["sync"] = sync_results

    # Finalize pipeline metadata
    finished = datetime.now(timezone.utc)
    pipeline["finished_at"] = finished.isoformat()
    pipeline["duration_seconds"] = round((finished - started).total_seconds(), 3)

    # Save pipeline.json to both run dir and latest
    write_json(run_dir / "pipeline.json", pipeline)
    write_json(LATEST_DIR / "pipeline.json", pipeline)

    # ==== 4. DB INGEST ====
    # All data is read from run_dir (single source of truth)
    print("\n--- DB ---")
    try:
        _write_to_postgres(pipeline["finished_at"], pipeline, run_dir)
        print("OK")
        pipeline["ingest"] = {"ok": True}
    except Exception as e:
        print(f"FAIL: {e}")
        pipeline["ingest"] = {"ok": False, "error": str(e)}
        # Re-save with ingest status
        write_json(run_dir / "pipeline.json", pipeline)
        write_json(LATEST_DIR / "pipeline.json", pipeline)

    _print_summary(pipeline)

    # ==== Exit code ====
    rc_cost_final = pipeline.get("costs", {}).get("exit_code")
    if isinstance(rc_cost_final, int) and rc_cost_final != 0:
        return 2

    if scrape_class == "fatal":
        return rc_scrape if rc_scrape != 0 else 1
    if scrape_class == "warn":
        return 2
    return 0