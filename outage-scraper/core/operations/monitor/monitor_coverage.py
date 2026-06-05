#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parents[3]  # /app
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.operations.transform.geo_normalization import GeoNormalizer  # noqa: E402


def _load_target_population() -> Dict[str, int]:
    config_path = REPO_ROOT / "config" / "metadata" / "target_population.json"
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
        return {k: v for k, v in data.items() if not k.startswith("_") and isinstance(v, int)}
    except Exception:
        return {}


TARGET_POPULATION: Dict[str, int] = _load_target_population()


# ---------------- Loaders ----------------
def load_json(path: Path, *, required: bool = True) -> Any:
    if not path.exists():
        if required:
            raise FileNotFoundError(f"Missing: {path.resolve()}")
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        if required:
            raise
        return None


def load_client_summary(path: Path, *, required: bool = True) -> List[Dict[str, Any]]:
    data = load_json(path, required=required)
    if data is None:
        return []
    if not isinstance(data, list):
        if required:
            raise ValueError("client_summary.json must be a JSON list of rows")
        return []
    return [r for r in data if isinstance(r, dict)]


def load_state_totals(path: Path, *, required: bool = True) -> Dict[str, Dict[str, Any]]:
    data = load_json(path, required=required)
    if data is None:
        return {}
    if not isinstance(data, dict):
        if required:
            raise ValueError("state_totals.json must be a dict")
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for k, v in data.items():
        if isinstance(k, str) and isinstance(v, dict):
            out[k] = v
    return out


def load_uscounties(
    path: Path,
    geo: GeoNormalizer,
) -> Tuple[Set[Tuple[str, str]], Set[str], Dict[str, Set[str]]]:
    """
    Returns:
      - by_state: set of (state_id, normalized_county_key)
      - any_state: set of normalized_county_key
      - counties_to_states: county_key -> set(states that contain that county key)
    """
    if not path.exists():
        raise FileNotFoundError(f"uscounties.csv not found: {path.resolve()}")

    by_state: Set[Tuple[str, str]] = set()
    any_state: Set[str] = set()
    counties_to_states: Dict[str, Set[str]] = {}

    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)

        # be tolerant across SimpleMaps versions
        cols = set(reader.fieldnames or [])
        if "state_id" not in cols:
            raise ValueError("uscounties.csv missing required column: state_id")

        county_col = "county"
        if "county_ascii" in cols:
            county_col = "county_ascii"
        elif "county" not in cols:
            raise ValueError("uscounties.csv missing required column: county (or county_ascii)")

        for row in reader:
            st = geo.normalize_state_code(row.get("state_id"))
            cn_key = geo.normalize_county_name(row.get(county_col))
            if st and cn_key:
                by_state.add((st, cn_key))
                any_state.add(cn_key)
                counties_to_states.setdefault(cn_key, set()).add(st)

    return by_state, any_state, counties_to_states


# ---------------- Validation helpers ----------------
def is_missing_field(value: Any, *, treat_zero_as_missing: bool = False) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        if value.strip() == "":
            return True
        try:
            iv = int(value.replace(",", "").strip())
            if treat_zero_as_missing and iv == 0:
                return True
        except Exception:
            return False
    if treat_zero_as_missing:
        try:
            if int(value) == 0:
                return True
        except Exception:
            pass
    return False


def build_state_coverage_report(state_totals: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    report: List[Dict[str, Any]] = []
    for state, target in TARGET_POPULATION.items():
        current_served = int(state_totals.get(state, {}).get("total_customers_served_reported", 0) or 0)
        coverage_pct = (current_served / target) * 100 if target > 0 else 0.0

        if current_served == 0:
            status = "NO DATA"
        elif coverage_pct < 50:
            status = "LOW"
        elif coverage_pct < 80:
            status = "PARTIAL"
        elif coverage_pct > 110:
            status = "OVERCOUNT"
        else:
            status = "OK"

        report.append(
            {
                "state": state,
                "target_population": target,
                "current_served": current_served,
                "coverage_percent": round(coverage_pct, 2),
                "status": status,
            }
        )

    report.sort(key=lambda r: r["coverage_percent"])
    extra_states = sorted(set(state_totals.keys()) - set(TARGET_POPULATION.keys()))

    return {
        "summary": {
            "states_tracked": len(report),
            "states_with_no_data": sum(1 for r in report if r["status"] == "NO DATA"),
            "states_below_80pct": sum(1 for r in report if r["coverage_percent"] < 80),
        },
        "states": report,
        "extra_states_not_in_target_list": extra_states,
        "notes": {"LOW": "< 50%", "PARTIAL": "50–80%", "OK": "80–110%", "OVERCOUNT": ">110%"},
    }


def validate_counties_and_clients(
    summary_rows: List[Dict[str, Any]],
    us_by_state: Optional[Set[Tuple[str, str]]],
    us_any_state: Optional[Set[str]],
    counties_to_states: Optional[Dict[str, Set[str]]],
    geo: GeoNormalizer,
) -> Dict[str, Any]:
    do_county_compare = bool(us_by_state) and bool(us_any_state) and bool(counties_to_states)

    missing_entries: List[Dict[str, Any]] = []
    missing_unique: Set[Tuple[Optional[str], str]] = set()
    unknown_entries: List[Dict[str, Any]] = []
    mismatch_entries: List[Dict[str, Any]] = []
    clients_without_counties: List[Dict[str, Any]] = []

    # key fields completeness
    required_fields = ["outage_events", "total_customers_out", "total_customers_served"]
    clients_missing_fields: List[Dict[str, Any]] = []
    missing_field_counts = {f: 0 for f in required_fields}

    total_county_keys_observed = 0  # raw keys observed across all county_breakdown dicts

    for row in summary_rows:
        client_id = row.get("client_id")
        region = row.get("region")
        state = geo.normalize_state_code(region)

        # missing fields
        missing_for_client: List[str] = []
        for f in required_fields:
            val = row.get(f)
            missing = is_missing_field(val, treat_zero_as_missing=(f == "total_customers_served"))
            if missing:
                missing_for_client.append(f)

        if missing_for_client:
            for f in missing_for_client:
                missing_field_counts[f] += 1
            clients_missing_fields.append(
                {
                    "client_id": client_id,
                    "region": region,
                    "backend": row.get("backend"),
                    "utility": row.get("utility"),
                    "missing_fields": missing_for_client,
                    "values": {f: row.get(f) for f in required_fields},
                }
            )

        cb = row.get("county_breakdown")
        if not isinstance(cb, dict) or not cb:
            clients_without_counties.append(
                {"client_id": client_id, "region": region, "backend": row.get("backend"), "utility": row.get("utility")}
            )
            continue

        total_county_keys_observed += len(cb)

        for county_raw in cb.keys():
            county_key = geo.normalize_county_name(county_raw)

            # unknown / un-normalizable county
            if not county_key or county_key.strip().upper() in {"UNKNOWN", "UNK"}:
                unknown_entries.append(
                    {
                        "client_id": client_id,
                        "region": region,
                        "backend": row.get("backend"),
                        "utility": row.get("utility"),
                        "county_raw": county_raw,
                        "state_normalized": state,
                    }
                )
                continue

            if not do_county_compare:
                continue

            # compare to SimpleMaps (exists anywhere)
            if county_key not in (us_any_state or set()):
                missing_entries.append(
                    {
                        "client_id": client_id,
                        "region": region,
                        "backend": row.get("backend"),
                        "utility": row.get("utility"),
                        "county_raw": county_raw,
                        "county_normalized_key": county_key,
                        "state_normalized": state,
                    }
                )
                missing_unique.add((state, county_key))
                continue

            # state mismatch: county exists somewhere, but not in this state
            if state is not None and (state, county_key) not in (us_by_state or set()):
                mismatch_entries.append(
                    {
                        "client_id": client_id,
                        "region": region,
                        "backend": row.get("backend"),
                        "utility": row.get("utility"),
                        "county_raw": county_raw,
                        "county_normalized_key": county_key,
                        "state_normalized": state,
                        "possible_states": sorted(list((counties_to_states or {}).get(county_key, set()))),
                    }
                )

    missing_counties_list = [
        {"state": st, "county_normalized_key": cn}
        for st, cn in sorted(missing_unique, key=lambda x: (x[0] or "", x[1]))
    ]

    return {
        "missing_counties_unique": missing_counties_list,
        "missing_county_occurrences": missing_entries,
        "unknown_county_occurrences": unknown_entries,
        "county_state_mismatch_occurrences": mismatch_entries,
        "clients_without_county_breakdown": clients_without_counties,
        "missing_fields": {
            "required_fields": required_fields,
            "missing_field_counts": missing_field_counts,
            "clients_with_any_missing_fields": len(clients_missing_fields),
            "clients": clients_missing_fields,
        },
        "summary": {
            "comparison_enabled": bool(do_county_compare),
            "total_county_keys_observed": total_county_keys_observed,
        },
    }


# ---------------- Runs scan + histogram + global coverage ----------------
def scan_county_totals_files(runs_root: Path, *, limit_days: Optional[int] = None) -> List[Path]:
    """
    Find all county_totals.json under runs_root/day/run/.
    """
    out: List[Path] = []
    if not runs_root.exists():
        return out

    day_dirs = [p for p in sorted(runs_root.iterdir()) if p.is_dir()]
    if limit_days is not None and limit_days > 0:
        day_dirs = day_dirs[-limit_days:]

    for day_dir in day_dirs:
        for run_dir in sorted(day_dir.iterdir()):
            if not run_dir.is_dir():
                continue
            p = run_dir / "county_totals.json"
            if p.exists():
                out.append(p)

    return out


def compute_county_histogram_from_runs(
    county_totals_files: List[Path],
    *,
    geo: GeoNormalizer,
    reference_by_state: Optional[Dict[str, Set[str]]] = None,
    exclude_states: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """
    Builds:
      - histogram: { "ST|county_key": run_count }  (validated if reference provided)
      - coverage: unique_valid / total_reference
    """
    exclude_states = exclude_states or set()

    histogram: Dict[str, int] = {}
    unique_valid: Set[str] = set()
    unique_seen_any: Set[str] = set()

    for p in county_totals_files:
        data = load_json(p, required=False)
        if not isinstance(data, dict):
            continue

        for st_raw, counties in data.items():
            st = geo.normalize_state_code(st_raw)
            if not st or st in exclude_states:
                continue

            if not isinstance(counties, dict):
                continue

            for county_raw in counties.keys():
                ck = geo.normalize_county_name(county_raw)
                if not ck:
                    continue

                key = f"{st}|{ck}"
                unique_seen_any.add(key)

                # validate against reference if available
                if reference_by_state is not None:
                    if ck not in reference_by_state.get(st, set()):
                        continue

                unique_valid.add(key)
                histogram[key] = histogram.get(key, 0) + 1

    total_reference = None
    if reference_by_state is not None:
        total_reference = sum(len(v) for st, v in reference_by_state.items() if st not in exclude_states)

    coverage_pct = None
    if total_reference and total_reference > 0:
        coverage_pct = round(100.0 * (len(unique_valid) / float(total_reference)), 4)

    return {
        "runs_with_county_totals": len(county_totals_files),
        "unique_counties_seen_any": len(unique_seen_any),
        "unique_counties_validated": len(unique_valid),
        "reference_total_counties": total_reference,
        "coverage_percent": coverage_pct,
        "histogram": histogram,
        "notes": {
            "histogram_key_format": "STATE|normalized_county_key",
            "validated_only": reference_by_state is not None,
            "excluded_states": sorted(list(exclude_states)),
        },
    }


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Coverage + county validation (trimmed + histogram)")

    parser.add_argument("--export-dir", type=str, default=str(EXPORT_DIR_DEFAULT))
    parser.add_argument("--out-dir", type=str, default=str(OUT_DIR_DEFAULT))

    parser.add_argument("--runs-root", type=str, default=str(RUNS_ROOT_DEFAULT))
    parser.add_argument("--limit-days", type=int, default=0, help="Only scan last N day folders (0 = all)")

    parser.add_argument("--uscounties-csv", type=str, default=str(USCOUNTIES_CSV_DEFAULT))
    parser.add_argument("--skip-uscounties", action="store_true", default=False)

    args = parser.parse_args()

    export_dir = Path(args.export_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    runs_root = Path(args.runs_root)
    limit_days = args.limit_days if args.limit_days and args.limit_days > 0 else None

    client_summary_path = export_dir / "client_summary.json"
    state_totals_path = export_dir / "state_totals.json"

    geo = GeoNormalizer()

    summary_rows = load_client_summary(client_summary_path, required=False)
    state_totals = load_state_totals(state_totals_path, required=False)

    # Optional SimpleMaps reference
    us_by_state: Optional[Set[Tuple[str, str]]] = None
    us_any_state: Optional[Set[str]] = None
    counties_to_states: Optional[Dict[str, Set[str]]] = None
    reference_by_state: Optional[Dict[str, Set[str]]] = None

    if not args.skip_uscounties:
        us_path = Path(args.uscounties_csv)
        if us_path.exists():
            us_by_state, us_any_state, counties_to_states = load_uscounties(us_path, geo)
            # build reference map for histogram coverage math
            reference_by_state = {}
            for st, ck in us_by_state:
                reference_by_state.setdefault(st, set()).add(ck)

    # If export inputs missing, still write minimal summary; histogram can still run.
    if not summary_rows and not state_totals:
        write_json(
            out_dir / "coverage_summary.json",
            {
                "inputs_found": False,
                "export_dir": str(export_dir),
                "missing": {
                    "client_summary.json": str(client_summary_path),
                    "state_totals.json": str(state_totals_path),
                },
            },
        )
    else:
        # 1) state coverage
        state_coverage = build_state_coverage_report(state_totals)
        write_json(out_dir / "state_coverage_report.json", state_coverage)

        # 2) county + client validation (includes total_county_keys_observed)
        validation = validate_counties_and_clients(summary_rows, us_by_state, us_any_state, counties_to_states, geo)

        write_json(
            out_dir / "missing_counties_vs_uscounties.json",
            {
                "missing_counties_unique": validation["missing_counties_unique"],
                "missing_county_occurrences": validation["missing_county_occurrences"],
                "notes": {"comparison_enabled": validation["summary"]["comparison_enabled"]},
            },
        )

        write_json(
            out_dir / "unknown_counties.json",
            {
                "count": len(validation["unknown_county_occurrences"]),
                "occurrences": validation["unknown_county_occurrences"],
            },
        )

        write_json(
            out_dir / "county_state_mismatch.json",
            {
                "count": len(validation["county_state_mismatch_occurrences"]),
                "occurrences": validation["county_state_mismatch_occurrences"],
            },
        )

        write_json(
            out_dir / "clients_missing_county_breakdown.json",
            {
                "count": len(validation["clients_without_county_breakdown"]),
                "clients_without_county_breakdown": validation["clients_without_county_breakdown"],
            },
        )

        write_json(out_dir / "clients_missing_key_fields.json", validation["missing_fields"])

        # small rollup so DB inject can grab 1 place for extra counters
        write_json(
            out_dir / "coverage_summary.json",
            {
                "inputs_found": True,
                "export_dir": str(export_dir),
                "out_dir": str(out_dir),
                "comparison_enabled": validation["summary"]["comparison_enabled"],
                "total_county_keys_observed": validation["summary"]["total_county_keys_observed"],
                "counts": {
                    "missing_counties_unique": len(validation["missing_counties_unique"]),
                    "missing_county_occurrences": len(validation["missing_county_occurrences"]),
                    "unknown_county_occurrences": len(validation["unknown_county_occurrences"]),
                    "county_state_mismatch_occurrences": len(validation["county_state_mismatch_occurrences"]),
                    "clients_missing_county_breakdown": len(validation["clients_without_county_breakdown"]),
                    "clients_with_any_missing_key_fields": int(validation["missing_fields"]["clients_with_any_missing_fields"]),
                },
            },
        )

    # 3) county histogram + global county coverage (from runs/)
    county_files = scan_county_totals_files(runs_root, limit_days=limit_days)

    county_cov = compute_county_histogram_from_runs(
        county_files,
        geo=geo,
        reference_by_state=reference_by_state,   # None -> no validation, still computes unique counts
        exclude_states={"VI"},                   # matches your prior behavior
    )

    write_json(out_dir / "county_coverage_histogram.json", county_cov["histogram"])
    write_json(out_dir / "county_coverage_summary.json", {k: v for k, v in county_cov.items() if k != "histogram"})
    print("Success")

if __name__ == "__main__":
    main()