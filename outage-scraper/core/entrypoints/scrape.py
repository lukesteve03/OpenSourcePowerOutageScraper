#!/usr/bin/env python3
"""
Power outage scraper entry point (Docker / CLI).

Writes all output into a timestamped run directory:
  /data/runs/YYYYMMDD/HHMMSSZ/
    ├── run_meta.json
    ├── raw_data_snapshot.json
    ├── client_summary.json
    ├── state_totals.json
    └── county_totals.json

The pipeline orchestrator (pipeline.py) is responsible for copying
outputs to /data/latest/ and archiving cost monitor outputs into
the same run directory.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

# --- ensure "core" imports work regardless of cwd ---
REPO_ROOT = Path(__file__).resolve().parents[2]  # /app
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import truststore
truststore.inject_into_ssl()

from core.entrypoints.runner import Runner
from core.registry.runner_registry import RunnerConfig
from core.operations.utils import to_int, write_json


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Power outage scraper (docker entrypoint)")

    g = p.add_mutually_exclusive_group()
    g.add_argument("--client", type=str, help="Run a single client_id (debug).")
    g.add_argument("--all", action="store_true", help="Run all clients (default).")

    p.add_argument("--backend", action="append", default=None, help="Filter to backend(s). Repeatable.")

    p.add_argument("--list", action="store_true", help="List client IDs and exit.")
    p.add_argument("--list-backends", action="store_true", help="List backends and exit.")

    p.add_argument(
        "--out-dir",
        type=str,
        default=os.environ.get("OUT_DIR", "/data"),
        help="Root output directory (default: OUT_DIR env or /data).",
    )
    p.add_argument(
        "--no-write",
        action="store_true",
        help="Do not write files (just print JSON to stdout).",
    )
    p.add_argument("--run-id", type=str, default=None, help="Override run id (YYYYMMDDTHHMMSSZ).")

    # Config paths
    base = os.environ.get("SOURCES_CONFIG_DIR", "./config/sources_config")
    p.add_argument("--kubra-config", type=str, default=str(Path(base) / "kubra_sources.json"))
    p.add_argument("--kubra-v2-config", type=str, default=str(Path(base) / "kubra_v2_sources.json"))
    p.add_argument("--esri-config", type=str, default=str(Path(base) / "esri_sources.json"))
    p.add_argument("--cloud-coop-config", type=str, default=str(Path(base) / "cloud_coop_sources.json"))
    p.add_argument("--datacapable-config", type=str, default=str(Path(base) / "datacapable_sources.json"))
    p.add_argument("--datacapable-v2-config", type=str, default=str(Path(base) / "datacapable_v2_sources.json"))
    p.add_argument("--outageeventjson-config", type=str, default=str(Path(base) / "outageeventjson_sources.json"))
    p.add_argument("--pacificorp-config", type=str, default=str(Path(base) / "pacificorp_sources.json"))
    p.add_argument("--dstring-config", type=str, default=str(Path(base) / "dstring_sources.json"))

    return p


def utc_run_id(now: Optional[datetime] = None) -> str:
    now = now or datetime.now(timezone.utc)
    return now.strftime("%Y%m%dT%H%M%SZ")


def make_run_dir(out_root: Path, run_id: str) -> Path:
    """Create /data/runs/YYYYMMDD/HHMMSSZ/"""
    day = run_id[:8]
    t = run_id.split("T", 1)[1]
    run_dir = out_root / "runs" / day / t
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def compute_run_meta(
    snapshot: Dict[str, Any],
    *,
    started_at: str,
    finished_at: str,
    duration_s: float,
) -> Dict[str, Any]:
    clients = snapshot.get("clients", {}) or {}
    ok = 0
    failed = 0
    errors: Dict[str, str] = {}

    for cid, payload in clients.items():
        if isinstance(payload, dict) and payload.get("error"):
            failed += 1
            errors[cid] = str(payload.get("error"))
        else:
            ok += 1

    return {
        "run_started_at": started_at,
        "run_finished_at": finished_at,
        "duration_seconds": round(duration_s, 3),
        "schema_version": snapshot.get("schema_version"),
        "generated_at": snapshot.get("generated_at"),
        "clients_total": ok + failed,
        "clients_ok": ok,
        "clients_failed": failed,
        "errors": errors,
        "global_totals": snapshot.get("global_totals", {}),
        "filters": snapshot.get("filters", {}),
    }


def main() -> None:
    args = build_parser().parse_args()

    runner = Runner(
        RunnerConfig(
            kubra_config_path=args.kubra_config,
            kubra_v2_config_path=args.kubra_v2_config,
            esri_config_path=args.esri_config,
            cloud_coop_config_path=args.cloud_coop_config,
            datacapable_config_path=args.datacapable_config,
            datacapable_v2_config_path=args.datacapable_v2_config,
            outageeventjson_config_path=args.outageeventjson_config,
            pacificorp_config_path=args.pacificorp_config,
            dstring_config_path=args.dstring_config,
        )
    )

    if args.list_backends:
        for b in sorted(runner.VALID_BACKENDS):
            print(b)
        return

    if args.list:
        if args.backend:
            out = set()
            for b in args.backend:
                for cid in runner.list_clients(backend=b):
                    out.add(cid)
            for cid in sorted(out):
                print(cid)
        else:
            for cid in runner.list_clients():
                print(cid)
        return

    started = datetime.now(timezone.utc)
    started_iso = started.isoformat()
    t0 = time.time()

    # ---- run ----
    if args.client:
        snapshot = runner.collect_one(args.client)
    else:
        snapshot = runner.collect_all(backends=args.backend)

    finished = datetime.now(timezone.utc)
    finished_iso = finished.isoformat()
    duration = time.time() - t0

    # ---- derive ----
    client_summary = runner.compute_client_summary(snapshot, include_counties=True, max_counties=None)
    state_totals, county_totals = runner.compute_state_and_county_totals(snapshot)
    meta = compute_run_meta(snapshot, started_at=started_iso, finished_at=finished_iso, duration_s=duration)

    # ---- output ----
    if args.no_write:
        print(json.dumps({"meta": meta, "snapshot": snapshot}, indent=2))
        return

    out_root = Path(args.out_dir)
    run_id = args.run_id or utc_run_id(started)
    run_dir = make_run_dir(out_root, run_id)

    # Write scrape outputs to run dir ONLY — pipeline handles /latest/
    write_json(run_dir / "run_meta.json", meta)
    write_json(run_dir / "raw_data_snapshot.json", snapshot)
    write_json(run_dir / "client_summary.json", client_summary)
    write_json(run_dir / "state_totals.json", state_totals)
    write_json(run_dir / "county_totals.json", county_totals)

    print(f"\nWrote scrape outputs to {run_dir}")

    if meta["clients_failed"] > 0:
        sys.exit(2)


if __name__ == "__main__":
    main()