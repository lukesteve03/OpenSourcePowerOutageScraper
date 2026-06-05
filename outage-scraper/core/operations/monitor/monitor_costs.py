#!/usr/bin/env python3
"""
Compute outage monetary loss using:
  - ICE  (Interruption Cost Estimate) for localized / short-duration costs
  - POET (Power Outage Economics Tool) for GDP-proxy losses, with duration-
    sensitive non-linear scaling calibrated from the Berkeley Lab / Nature
    Communications study (Sue Wing et al. 2025).

Honest Berkeley-style split framework:
  1) ICE direct customer interruption cost (recommended <= 24h outages)
  2) POET-transfer macroeconomic GDP loss (long-duration layer)
  3) Hybrid: residential ICE + POET macro (recommended > 24h outages)
  4) Composite upper bound (diagnostic only; likely overlapping)

Denominator policy (for GDP scaling / affected_frac):
  1) Use customers_served_used (measured county served if present; else baseline allocated)
  2) Else use population (reasonable fallback)
  3) Else (no denominator) affected_frac = 0 and flag it

State-anchored served baseline:
  - Load state_totals.json authoritative state served totals.
  - Allocate state served into ALL counties in that state by population share.
  - Use measured county served when present; otherwise fall back to allocated baseline.

Multi-snapshot mode (--runs-dir) averages snapshots across date ranges.
CSV export is opt-in via --write-csv.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from io import StringIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

GDP_UNIT_MULTIPLIER = 1000.0  # BEA CAGDP1 Levels are "Thousands of dollars"

POET_ANCHOR_3DAY_FRAC_DEFAULT = 0.026
POET_ANCHOR_14DAY_FRAC_DEFAULT = 0.104
POET_PENETRATION_GAMMA_DEFAULT = 0.35
POET_K_GDP_DEFAULT = 1.0

ICE_RATE_RES_DEFAULT = 2.61
ICE_RATE_COM_DEFAULT = 79.0
ICE_RATE_IND_DEFAULT = 23150.0
ICE_MAX_HOURS_RECOMMENDED_DEFAULT = 24.0

APP_DIR = Path(os.environ.get("APP_DIR", "/app"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
EXPORT_DIR = Path(os.environ.get("EXPORT_DIR", str(DATA_DIR / "exports")))
MONITOR_OUT_DIR = Path(os.environ.get("MONITOR_OUT_DIR", str(DATA_DIR / "monitoring")))

_SCRIPT_DIR = Path(__file__).resolve().parent.parent.parent.parent

_DEFAULT_FIPS_REF = _SCRIPT_DIR / "us_region_data" / "FIPS_Reference_Table.csv"
_DEFAULT_COUNTY_GDP = _SCRIPT_DIR / "us_region_data" / "county_GDP.csv"
_DEFAULT_COUNTY_POP = _SCRIPT_DIR / "config" / "metadata" / "county_population_2024.json"
_DEFAULT_STATE_MIX = _SCRIPT_DIR / "config" / "metadata" / "state_customer_mix_2024.json"
_DEFAULT_ICE_PARAMS = _SCRIPT_DIR / "config" / "metadata" / "ice_params.json"

_COUNTY_SUFFIX_PATTERNS = [
    r"\s+COUNTY$", r"\s+PARISH$", r"\s+BOROUGH$",
    r"\s+CENSUS\s+AREA$", r"\s+CITY\s+AND\s+BOROUGH$",
    r"\s+MUNICIPALITY$", r"\s+CITY$",
]


# ----------------------------
# Helpers
# ----------------------------

def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True), encoding="utf-8")


def to_int(x: Any) -> int:
    if x is None:
        return 0
    if isinstance(x, float) and math.isnan(x):
        return 0
    s = str(x).strip().replace(",", "")
    if s in ("", ".", "NA", "N/A", "nan", "None"):
        return 0
    try:
        return int(float(s))
    except Exception:
        return 0


def to_float(x: Any) -> float:
    if x is None:
        return 0.0
    if isinstance(x, float) and math.isnan(x):
        return 0.0
    s = str(x).strip().replace(",", "")
    if s in ("", ".", "NA", "N/A", "nan", "None"):
        return 0.0
    try:
        return float(s)
    except Exception:
        return 0.0


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def norm_county(name: str) -> str:
    s = (name or "").strip().upper()
    s = s.split(",")[0].strip()
    for pat in _COUNTY_SUFFIX_PATTERNS:
        s = re.sub(pat, "", s)
    s = re.sub(r"[^A-Z0-9\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def split_int_by_weights(total: int, weights: Dict[str, int]) -> Dict[str, int]:
    if total <= 0 or not weights:
        return {k: 0 for k in weights}
    s = sum(max(0, int(w)) for w in weights.values())
    if s <= 0:
        keys = list(weights.keys())
        base = total // len(keys)
        rem = total - base * len(keys)
        out = {k: base for k in keys}
        for i in range(rem):
            out[keys[i]] += 1
        return out
    scaled = {k: (max(0, int(w)) / s) * total for k, w in weights.items()}
    floors = {k: int(v // 1) for k, v in scaled.items()}
    rem = total - sum(floors.values())
    fracs = sorted(((k, scaled[k] - floors[k]) for k in scaled), key=lambda t: t[1], reverse=True)
    for i in range(rem):
        floors[fracs[i % len(fracs)][0]] += 1
    return floors


def fit_power_law_from_two_anchors(day1: float, frac1: float, day2: float, frac2: float) -> Tuple[float, float]:
    if day1 <= 0 or day2 <= 0 or frac1 <= 0 or frac2 <= 0:
        raise ValueError("POET anchors must be positive")
    b = math.log(frac2 / frac1) / math.log(day2 / day1)
    a = frac1 / (day1 ** b)
    return a, b


def round_float_dict(d: Dict[str, float], digits: int = 3) -> Dict[str, float]:
    return {k: round(float(v), digits) for k, v in d.items()}




# ----------------------------
# POET transfer model
# ----------------------------

def poet_full_territory_loss_fraction(duration_days: float, a: float, b: float) -> float:
    if duration_days <= 0:
        return 0.0
    return clamp(a * (duration_days ** b), 0.0, 1.0)


def poet_full_territory_multiplier(duration_days: float, a: float, b: float) -> float:
    if duration_days <= 0:
        return 0.0
    direct_frac = duration_days / 365.0
    if direct_frac <= 0:
        return 0.0
    return poet_full_territory_loss_fraction(duration_days, a, b) / direct_frac


def poet_penetration_adjusted_multiplier(*, affected_frac_avg: float, duration_days: float, a: float, b: float, gamma: float) -> float:
    af = clamp(affected_frac_avg, 0.0, 1.0)
    gamma = max(float(gamma), 1e-9)
    full_mult = max(1.0, poet_full_territory_multiplier(duration_days, a, b))
    return 1.0 + (full_mult - 1.0) * (af ** gamma)




# ----------------------------
# Snapshot ingestion / aggregation
# ----------------------------

def _parse_run_date(folder_name: str) -> Optional[date]:
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", folder_name.strip())
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def collect_snapshot_dirs(runs_dir: Path, date_from: date, date_to: date) -> List[Path]:
    if not runs_dir.is_dir():
        raise RuntimeError(f"--runs-dir not found: {runs_dir}")
    out: List[Path] = []
    for date_dir in sorted(runs_dir.iterdir()):
        if not date_dir.is_dir():
            continue
        d = _parse_run_date(date_dir.name)
        if d is None or not (date_from <= d <= date_to):
            continue
        if (date_dir / "county_totals.json").exists() and (date_dir / "state_totals.json").exists():
            out.append(date_dir)
            continue
        for snap_dir in sorted(date_dir.iterdir()):
            if snap_dir.is_dir() and (snap_dir / "county_totals.json").exists() and (snap_dir / "state_totals.json").exists():
                out.append(snap_dir)
    return out


def aggregate_snapshots(snapshot_dirs: List[Path], state_filter: Optional[Set[str]] = None) -> Tuple[Dict[str, Any], Dict[str, Any], int, Dict[str, Any], Dict[str, Any]]:
    if not snapshot_dirs:
        raise RuntimeError("No snapshot directories found for the given date range.")

    county_acc: Dict[str, Dict[str, Dict[str, float]]] = {}
    state_acc: Dict[str, Dict[str, float]] = {}
    peak_acc: Dict[str, Dict[str, Any]] = {}
    daily_acc: Dict[str, Dict[str, Dict[str, float]]] = {}
    n = 0

    for snap_dir in snapshot_dirs:
        try:
            ct = read_json(snap_dir / "county_totals.json")
            st = read_json(snap_dir / "state_totals.json")
        except Exception as e:
            print(f"  [WARN] Skipping {snap_dir}: {e}")
            continue
        if not isinstance(ct, dict) or not isinstance(st, dict):
            print(f"  [WARN] Skipping {snap_dir}: unexpected JSON structure")
            continue

        n += 1
        snap_date_str: Optional[str] = None
        for candidate in (snap_dir.parent.name, snap_dir.name):
            d = _parse_run_date(candidate)
            if d:
                snap_date_str = str(d)
                break

        for state_key, counties in ct.items():
            su = str(state_key).strip().upper()
            if state_filter and su not in state_filter:
                continue
            if not isinstance(counties, dict):
                continue
            county_acc.setdefault(su, {})
            for county_name, rec in counties.items():
                if not isinstance(rec, dict):
                    continue
                bucket = county_acc[su].setdefault(county_name, {"out_sum": 0.0, "served_max": 0.0})
                bucket["out_sum"] += to_int(rec.get("total_customers_out"))
                bucket["served_max"] = max(bucket["served_max"], to_int(rec.get("total_customers_served_from_counties")))

        for state_key, rec in st.items():
            su = str(state_key).strip().upper()
            if state_filter and su not in state_filter:
                continue
            if not isinstance(rec, dict):
                continue
            state_out = to_int(rec.get("total_customers_out"))
            bucket = state_acc.setdefault(su, {
                "out_sum": 0.0,
                "served_reported_max": 0.0,
                "out_from_counties_sum": 0.0,
                "served_discrepancy_sum": 0.0,
                "out_discrepancy_sum": 0.0,
                "completeness_sum": 0.0,
                "county_rows_present_max": 0.0,
                "county_rows_total_max": 0.0,
            })
            bucket["out_sum"] += state_out
            bucket["served_reported_max"] = max(bucket["served_reported_max"], to_int(rec.get("total_customers_served_reported")))
            bucket["out_from_counties_sum"] += to_int(rec.get("total_customers_out_from_counties"))
            bucket["served_discrepancy_sum"] += to_int(rec.get("served_discrepancy") or rec.get("served_discrepancy_avg"))
            bucket["out_discrepancy_sum"] += to_int(rec.get("out_discrepancy") or rec.get("out_discrepancy_avg"))
            bucket["completeness_sum"] += to_float(rec.get("county_served_completeness_percent") or rec.get("scraper_completeness_pct_avg"))
            bucket["county_rows_present_max"] = max(bucket["county_rows_present_max"], to_int(rec.get("county_served_rows_present") or rec.get("scraper_county_rows_with_outages")))
            bucket["county_rows_total_max"] = max(bucket["county_rows_total_max"], to_int(rec.get("county_rows_total") or rec.get("scraper_county_rows_total_seen")))

            if su not in peak_acc or state_out > peak_acc[su]["customers_out"]:
                peak_acc[su] = {
                    "customers_out": state_out,
                    "snapshot_dir": str(snap_dir),
                    "snapshot_date": snap_date_str,
                }

            if snap_date_str:
                day_bucket = daily_acc.setdefault(su, {}).setdefault(snap_date_str, {"out_sum": 0.0, "n": 0.0})
                day_bucket["out_sum"] += state_out
                day_bucket["n"] += 1

    if n == 0:
        raise RuntimeError("All snapshot directories were skipped due to errors.")

    merged_county: Dict[str, Any] = {}
    for su, counties in county_acc.items():
        merged_county[su] = {}
        for county_name, acc in counties.items():
            merged_county[su][county_name] = {
                "total_customers_out": round(acc["out_sum"] / n),
                "total_customers_served_from_counties": int(acc["served_max"]),
            }

    merged_state: Dict[str, Any] = {}
    for su, acc in state_acc.items():
        merged_state[su] = {
            "total_customers_out": round(acc["out_sum"] / n),
            "total_customers_out_from_counties": round(acc["out_from_counties_sum"] / n),
            "total_customers_served_reported": int(acc["served_reported_max"]),
            "served_discrepancy_avg": round(acc["served_discrepancy_sum"] / n),
            "out_discrepancy_avg": round(acc["out_discrepancy_sum"] / n),
            "scraper_completeness_pct_avg": round(acc["completeness_sum"] / n, 2),
            "scraper_county_rows_with_outages": int(acc["county_rows_present_max"]),
            "scraper_county_rows_total_seen": int(acc["county_rows_total_max"]),
        }

    daily_series: Dict[str, Dict[str, int]] = {}
    for su, days in daily_acc.items():
        daily_series[su] = {day: round(v["out_sum"] / v["n"]) for day, v in sorted(days.items())}

    return merged_county, merged_state, n, peak_acc, daily_series




# ----------------------------
# Reference loaders
# ----------------------------

def load_fips_map(fips_csv: Path) -> Dict[Tuple[str, str], str]:
    mapping: Dict[Tuple[str, str], str] = {}
    with fips_csv.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        required = {"State Code", "County Name", "StCnty FIPS Code"}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise RuntimeError(f"FIPS reference missing columns: {sorted(missing)}")
        for row in reader:
            st = (row.get("State Code") or "").strip().upper()
            county = norm_county(row.get("County Name") or "")
            fips = (row.get("StCnty FIPS Code") or "").strip().zfill(5)
            if st and county and fips:
                mapping.setdefault((st, county), fips)
    return mapping


def load_gdp_map(gdp_csv: Path, gdp_year: Optional[int] = None) -> Tuple[Dict[str, float], int]:
    lines = gdp_csv.read_text(encoding="utf-8-sig").splitlines()
    header_line_idx: Optional[int] = None
    for i, line in enumerate(lines[:50]):
        cols = [c.strip() for c in line.split(",")]
        if "GeoFIPS" in cols and "GeoName" in cols and any(re.fullmatch(r"\d{4}", c) for c in cols):
            header_line_idx = i
            break
    if header_line_idx is None:
        raise RuntimeError(f"Could not find GDP header row in first 50 lines of {gdp_csv}")
    reader = csv.DictReader(StringIO("\n".join(lines[header_line_idx:])))
    years = sorted(int(c) for c in (reader.fieldnames or []) if re.fullmatch(r"\d{4}", c.strip()))
    if not years:
        raise RuntimeError("No GDP year columns found")
    year_used = gdp_year if gdp_year in years else years[-1]
    out: Dict[str, float] = {}
    for row in reader:
        fips = (row.get("GeoFIPS") or "").strip().zfill(5)
        gdp = to_float(row.get(str(year_used)))
        if fips and gdp > 0:
            out[fips] = gdp * GDP_UNIT_MULTIPLIER
    return out, year_used


def load_state_mix(state_mix_json: Path) -> Dict[str, Dict[str, float]]:
    obj = read_json(state_mix_json)
    states = obj.get("states", obj)
    out: Dict[str, Dict[str, float]] = {}
    for st, rec in states.items():
        if not isinstance(rec, dict):
            continue
        res = float(rec.get("res", 0.0))
        com = float(rec.get("com", 0.0))
        ind = float(rec.get("ind", 0.0))
        s = res + com + ind
        if s > 0:
            out[str(st).strip().upper()] = {"res": res / s, "com": com / s, "ind": ind / s}
    return out


def load_ice_params(path: Optional[Path]) -> Dict[str, float]:
    defaults = {"res": ICE_RATE_RES_DEFAULT, "com": ICE_RATE_COM_DEFAULT, "ind": ICE_RATE_IND_DEFAULT}
    if path is None or not path.exists():
        return defaults
    obj = read_json(path)
    rec = obj.get("cost_per_customer_hour_usd", obj)
    return {
        "res": float(rec.get("res", defaults["res"])),
        "com": float(rec.get("com", defaults["com"])),
        "ind": float(rec.get("ind", defaults["ind"])),
    }


def load_population_map(pop_json: Optional[Path]) -> Tuple[Dict[str, int], Optional[int]]:
    if pop_json is None or not pop_json.exists():
        return {}, None
    obj = read_json(pop_json)
    year = obj.get("year")
    year_i = int(year) if year is not None else None
    out: Dict[str, int] = {}
    for fips, rec in (obj.get("counties") or {}).items():
        if isinstance(rec, dict):
            pop = to_int(rec.get("population"))
            if pop > 0:
                out[str(fips).zfill(5)] = pop
    return out, year_i


def build_county_universe_from_fips(fips_map: Dict[Tuple[str, str], str], pop_by_fips: Dict[str, int], state_filter: Optional[Set[str]] = None) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for (st, county_norm), fips in fips_map.items():
        if state_filter and st not in state_filter:
            continue
        if fips not in pop_by_fips:
            continue
        out.setdefault(st, []).append(county_norm)
    for st in list(out.keys()):
        out[st] = sorted(set(out[st]))
    return out


def build_served_baseline_by_state(fips_map: Dict[Tuple[str, str], str], pop_by_fips: Dict[str, int], state_totals: Dict[str, Any]) -> Dict[str, Dict[str, int]]:
    counties_by_state: Dict[str, Dict[str, str]] = {}
    for (st, county_norm), fips in fips_map.items():
        counties_by_state.setdefault(st, {})[county_norm] = fips
    baseline: Dict[str, Dict[str, int]] = {}
    for st, county_to_fips in counties_by_state.items():
        state_served = to_int((state_totals.get(st) or {}).get("total_customers_served_reported"))
        weights = {cn: pop_by_fips.get(fip, 0) for cn, fip in county_to_fips.items() if pop_by_fips.get(fip, 0) > 0}
        alloc = split_int_by_weights(state_served, weights) if state_served > 0 and weights else {}
        baseline[st] = {cn: alloc.get(cn, 0) for cn in county_to_fips}
    return baseline

# ---------------------------------------------------------------------------
# Core model
# ---------------------------------------------------------------------------

@dataclass
class ModelConfig:
    outage_duration_days: float
    ice_max_hours_recommended: float
    poet_a: float
    poet_b: float
    poet_k_gdp: float
    poet_gamma: float
    ice_rates: Dict[str, float]
    uncertainty_k_low_mult: float
    uncertainty_k_high_mult: float
    uncertainty_gamma_low_mult: float
    uncertainty_gamma_high_mult: float


def compute_poet_low_base_high(*, direct_exposure: float, affected_frac_avg: float, cfg: ModelConfig) -> Dict[str, float]:
    scenarios = {
        "low": {
            "k": cfg.poet_k_gdp * cfg.uncertainty_k_low_mult,
            "gamma": cfg.poet_gamma * cfg.uncertainty_gamma_low_mult,
        },
        "base": {
            "k": cfg.poet_k_gdp,
            "gamma": cfg.poet_gamma,
        },
        "high": {
            "k": cfg.poet_k_gdp * cfg.uncertainty_k_high_mult,
            "gamma": cfg.poet_gamma * cfg.uncertainty_gamma_high_mult,
        },
    }

    out: Dict[str, float] = {}
    for label, sc in scenarios.items():
        mult = poet_penetration_adjusted_multiplier(
            affected_frac_avg=affected_frac_avg,
            duration_days=cfg.outage_duration_days,
            a=cfg.poet_a,
            b=cfg.poet_b,
            gamma=sc["gamma"],
        )
        out[label] = direct_exposure * mult * sc["k"]
    return out


def compute_county_costs(
    county_totals: Dict[str, Any],
    state_totals: Dict[str, Any],
    county_universe: Dict[str, List[str]],
    served_baseline: Dict[str, Dict[str, int]],
    fips_map: Dict[Tuple[str, str], str],
    gdp_by_fips: Dict[str, float],
    pop_by_fips: Dict[str, int],
    state_mix: Dict[str, Dict[str, float]],
    cfg: ModelConfig,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    county_out: Dict[str, Any] = {}

    total_hours = cfg.outage_duration_days * 24.0
    recommended_ice_hours = min(total_hours, cfg.ice_max_hours_recommended)
    full_frac = poet_full_territory_loss_fraction(cfg.outage_duration_days, cfg.poet_a, cfg.poet_b)
    full_mult = poet_full_territory_multiplier(cfg.outage_duration_days, cfg.poet_a, cfg.poet_b)

    totals = {
        "customers_out_sum": 0,
        "customers_served_sum_used": 0,
        "customer_hours_interrupted": 0.0,
        "ice_direct_recommended_usd": 0.0,
        "ice_direct_full_duration_proxy_usd": 0.0,
        "poet_macro_direct_exposure_usd": 0.0,
        "poet_macro_gdp_loss_usd_low": 0.0,
        "poet_macro_gdp_loss_usd_base": 0.0,
        "poet_macro_gdp_loss_usd_high": 0.0,
        "hybrid_residential_plus_macro_usd_low": 0.0,
        "hybrid_residential_plus_macro_usd_base": 0.0,
        "hybrid_residential_plus_macro_usd_high": 0.0,
        "composite_upper_bound_usd_low": 0.0,
        "composite_upper_bound_usd_base": 0.0,
        "composite_upper_bound_usd_high": 0.0,
        "counties_emitted": 0,
    }

    for st, county_norms in county_universe.items():
        st = st.strip().upper()
        mix = state_mix.get(st, {"res": 0.90, "com": 0.095, "ind": 0.005})
        observed_lookup: Dict[str, Tuple[str, Dict[str, Any]]] = {}
        for raw_name, rec in (county_totals.get(st) or {}).items():
            observed_lookup[norm_county(str(raw_name))] = (str(raw_name), rec if isinstance(rec, dict) else {})

        st_meta = state_totals.get(st) or {}
        st_served_reported = to_int(st_meta.get("total_customers_served_reported"))
        st_served_discrepancy = to_int(st_meta.get("served_discrepancy") or st_meta.get("served_discrepancy_avg"))
        st_out_discrepancy = to_int(st_meta.get("out_discrepancy") or st_meta.get("out_discrepancy_avg"))
        st_completeness_pct = to_float(st_meta.get("scraper_completeness_pct_avg") or st_meta.get("county_served_completeness_percent"))

        for county_norm in county_norms:
            raw_name, rec = observed_lookup.get(county_norm, (county_norm, {}))
            key = f"{st}|{county_norm}"

            customers_out_avg = to_int(rec.get("total_customers_out"))
            served_used = to_int((served_baseline.get(st) or {}).get(county_norm))
            denominator = served_used if served_used > 0 else 0
            affected_frac_avg = clamp((customers_out_avg / denominator) if denominator > 0 else 0.0, 0.0, 1.0)
            customer_hours_interrupted = customers_out_avg * total_hours

            fips = fips_map.get((st, county_norm))
            population = pop_by_fips.get(fips, 0) if fips else 0
            gdp_annual = gdp_by_fips.get(fips, 0.0) if fips else 0.0

            weighted_rate = (
                mix["res"] * cfg.ice_rates["res"]
                + mix["com"] * cfg.ice_rates["com"]
                + mix["ind"] * cfg.ice_rates["ind"]
            )
            ice_direct_recommended = customers_out_avg * weighted_rate * recommended_ice_hours
            ice_direct_full_proxy = customers_out_avg * weighted_rate * total_hours
            ice_residential_recommended = customers_out_avg * mix["res"] * cfg.ice_rates["res"] * recommended_ice_hours
            ice_residential_full_proxy = customers_out_avg * mix["res"] * cfg.ice_rates["res"] * total_hours
            ice_by_class_full_proxy = {
                "residential": customers_out_avg * mix["res"] * cfg.ice_rates["res"] * total_hours,
                "commercial": customers_out_avg * mix["com"] * cfg.ice_rates["com"] * total_hours,
                "industrial": customers_out_avg * mix["ind"] * cfg.ice_rates["ind"] * total_hours,
            }

            direct_exposure = (gdp_annual / 365.0) * cfg.outage_duration_days * affected_frac_avg if gdp_annual > 0 else 0.0
            poet_lbh = compute_poet_low_base_high(
                direct_exposure=direct_exposure,
                affected_frac_avg=affected_frac_avg,
                cfg=cfg,
            )
            hybrid_lbh = {
                label: ice_residential_recommended + poet_lbh[label]
                for label in ("low", "base", "high")
            }
            composite_lbh = {
                label: ice_direct_full_proxy + poet_lbh[label]
                for label in ("low", "base", "high")
            }

            poet_mult_base = poet_penetration_adjusted_multiplier(
                affected_frac_avg=affected_frac_avg,
                duration_days=cfg.outage_duration_days,
                a=cfg.poet_a,
                b=cfg.poet_b,
                gamma=cfg.poet_gamma,
            )

            if total_hours <= 24.0:
                recommended_primary_metric = "ice_direct_recommended_usd"
                recommended_primary_value = ice_direct_recommended
                recommended_primary_range = None
                recommended_primary_note = "Recommended headline for short-duration outages: ICE direct only."
            else:
                recommended_primary_metric = "hybrid_residential_plus_macro_usd"
                recommended_primary_value = hybrid_lbh["base"]
                recommended_primary_range = round_float_dict(hybrid_lbh)
                recommended_primary_note = "Recommended headline for widespread long-duration outages: residential ICE plus POET-transfer macro loss."

            flags: List[str] = []
            if not fips:
                flags.append("missing_fips")
            if gdp_annual <= 0:
                flags.append("missing_gdp")
            if served_used <= 0:
                flags.append("served_baseline_missing")
            if st_served_reported <= 0:
                flags.append("state_served_reported_missing")
            if st_served_discrepancy != 0:
                flags.append("state_served_discrepancy_present")
            if st_out_discrepancy != 0:
                flags.append("state_out_discrepancy_present")

            county_out[key] = {
                "state": st,
                "county_name_raw": raw_name,
                "county_name_norm": county_norm,
                "county_fips": fips,
                "population": population if population > 0 else None,
                "gdp_annual_usd": round(gdp_annual, 3) if gdp_annual > 0 else 0.0,
                "customers_out_avg": customers_out_avg,
                "customers_served_used": served_used,
                "customer_hours_interrupted": round(customer_hours_interrupted, 3),
                "affected_frac_avg": round(affected_frac_avg, 8),
                "mix_customer_count_share": {k: round(v, 6) for k, v in mix.items()},
                "ice": {
                    "weighted_usd_per_customer_hour": round(weighted_rate, 6),
                    "recommended_hours_capped": round(recommended_ice_hours, 4),
                    "direct_recommended_usd": round(ice_direct_recommended, 3),
                    "direct_full_duration_proxy_usd": round(ice_direct_full_proxy, 3),
                    "residential_recommended_usd": round(ice_residential_recommended, 3),
                    "residential_full_duration_proxy_usd": round(ice_residential_full_proxy, 3),
                    "full_duration_proxy_by_class_usd": {k: round(v, 3) for k, v in ice_by_class_full_proxy.items()},
                },
                "poet_transfer": {
                    "outage_duration_days": cfg.outage_duration_days,
                    "poet_a": cfg.poet_a,
                    "poet_b": cfg.poet_b,
                    "full_territory_loss_fraction": round(full_frac, 8),
                    "full_territory_multiplier": round(full_mult, 6),
                    "penetration_gamma_base": round(cfg.poet_gamma, 6),
                    "k_gdp_base": round(cfg.poet_k_gdp, 6),
                    "direct_exposure_usd": round(direct_exposure, 3),
                    "penetration_adjusted_multiplier_base": round(poet_mult_base, 6),
                    "macro_gdp_loss_usd": round_float_dict(poet_lbh),
                },
                "recommended": {
                    "primary_metric": recommended_primary_metric,
                    "primary_value_usd": round(recommended_primary_value, 3),
                    "primary_range_usd": recommended_primary_range,
                    "hybrid_residential_plus_macro_usd": round_float_dict(hybrid_lbh),
                    "note": recommended_primary_note,
                },
                "diagnostic": {
                    "composite_upper_bound_usd": round_float_dict(composite_lbh),
                    "note": "Diagnostic only; full-duration ICE plus macro GDP loss is likely overlapping.",
                },
                "state_coverage": {
                    "state_served_reported": st_served_reported,
                    "served_discrepancy": st_served_discrepancy,
                    "out_discrepancy": st_out_discrepancy,
                    "scraper_completeness_pct": st_completeness_pct,
                },
                "flags": flags,
            }

            totals["customers_out_sum"] += customers_out_avg
            totals["customers_served_sum_used"] += served_used
            totals["customer_hours_interrupted"] += customer_hours_interrupted
            totals["ice_direct_recommended_usd"] += ice_direct_recommended
            totals["ice_direct_full_duration_proxy_usd"] += ice_direct_full_proxy
            totals["poet_macro_direct_exposure_usd"] += direct_exposure
            totals["poet_macro_gdp_loss_usd_low"] += poet_lbh["low"]
            totals["poet_macro_gdp_loss_usd_base"] += poet_lbh["base"]
            totals["poet_macro_gdp_loss_usd_high"] += poet_lbh["high"]
            totals["hybrid_residential_plus_macro_usd_low"] += hybrid_lbh["low"]
            totals["hybrid_residential_plus_macro_usd_base"] += hybrid_lbh["base"]
            totals["hybrid_residential_plus_macro_usd_high"] += hybrid_lbh["high"]
            totals["composite_upper_bound_usd_low"] += composite_lbh["low"]
            totals["composite_upper_bound_usd_base"] += composite_lbh["base"]
            totals["composite_upper_bound_usd_high"] += composite_lbh["high"]
            totals["counties_emitted"] += 1

    for k, v in list(totals.items()):
        if isinstance(v, float):
            totals[k] = round(v, 3)

    if total_hours <= 24.0:
        totals["recommended_primary_metric"] = "ice_direct_recommended_usd"
        totals["recommended_primary_value_usd"] = totals["ice_direct_recommended_usd"]
        totals["recommended_primary_range_usd"] = None
        totals["recommended_primary_note"] = "Recommended headline for short-duration outages: ICE direct only."
    else:
        totals["recommended_primary_metric"] = "hybrid_residential_plus_macro_usd"
        totals["recommended_primary_value_usd"] = totals["hybrid_residential_plus_macro_usd_base"]
        totals["recommended_primary_range_usd"] = {
            "low": totals["hybrid_residential_plus_macro_usd_low"],
            "base": totals["hybrid_residential_plus_macro_usd_base"],
            "high": totals["hybrid_residential_plus_macro_usd_high"],
        }
        totals["recommended_primary_note"] = "Recommended headline for widespread long-duration outages: residential ICE plus POET-transfer macro loss."

    return county_out, totals


def aggregate_state_totals(county_costs: Dict[str, Any], total_hours: float) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for rec in county_costs.values():
        st = rec["state"]
        bucket = out.setdefault(st, {
            "customers_out_avg": 0,
            "customers_served_used": 0,
            "customer_hours_interrupted": 0.0,
            "ice_direct_recommended_usd": 0.0,
            "ice_direct_full_duration_proxy_usd": 0.0,
            "poet_macro_direct_exposure_usd": 0.0,
            "poet_macro_gdp_loss_usd_low": 0.0,
            "poet_macro_gdp_loss_usd_base": 0.0,
            "poet_macro_gdp_loss_usd_high": 0.0,
            "hybrid_residential_plus_macro_usd_low": 0.0,
            "hybrid_residential_plus_macro_usd_base": 0.0,
            "hybrid_residential_plus_macro_usd_high": 0.0,
            "composite_upper_bound_usd_low": 0.0,
            "composite_upper_bound_usd_base": 0.0,
            "composite_upper_bound_usd_high": 0.0,
            "counties_count": 0,
        })
        bucket["customers_out_avg"] += rec.get("customers_out_avg", 0)
        bucket["customers_served_used"] += rec.get("customers_served_used", 0)
        bucket["customer_hours_interrupted"] += rec.get("customer_hours_interrupted", 0.0)
        bucket["ice_direct_recommended_usd"] += rec.get("ice", {}).get("direct_recommended_usd", 0.0)
        bucket["ice_direct_full_duration_proxy_usd"] += rec.get("ice", {}).get("direct_full_duration_proxy_usd", 0.0)
        bucket["poet_macro_direct_exposure_usd"] += rec.get("poet_transfer", {}).get("direct_exposure_usd", 0.0)
        poet_range = rec.get("poet_transfer", {}).get("macro_gdp_loss_usd", {})
        hybrid_range = rec.get("recommended", {}).get("hybrid_residential_plus_macro_usd", {})
        comp_range = rec.get("diagnostic", {}).get("composite_upper_bound_usd", {})
        bucket["poet_macro_gdp_loss_usd_low"] += to_float(poet_range.get("low"))
        bucket["poet_macro_gdp_loss_usd_base"] += to_float(poet_range.get("base"))
        bucket["poet_macro_gdp_loss_usd_high"] += to_float(poet_range.get("high"))
        bucket["hybrid_residential_plus_macro_usd_low"] += to_float(hybrid_range.get("low"))
        bucket["hybrid_residential_plus_macro_usd_base"] += to_float(hybrid_range.get("base"))
        bucket["hybrid_residential_plus_macro_usd_high"] += to_float(hybrid_range.get("high"))
        bucket["composite_upper_bound_usd_low"] += to_float(comp_range.get("low"))
        bucket["composite_upper_bound_usd_base"] += to_float(comp_range.get("base"))
        bucket["composite_upper_bound_usd_high"] += to_float(comp_range.get("high"))
        bucket["counties_count"] += 1

    for bucket in out.values():
        for k, v in list(bucket.items()):
            if isinstance(v, float):
                bucket[k] = round(v, 3)
        if total_hours <= 24.0:
            bucket["recommended_primary_metric"] = "ice_direct_recommended_usd"
            bucket["recommended_primary_value_usd"] = bucket["ice_direct_recommended_usd"]
            bucket["recommended_primary_range_usd"] = None
        else:
            bucket["recommended_primary_metric"] = "hybrid_residential_plus_macro_usd"
            bucket["recommended_primary_value_usd"] = bucket["hybrid_residential_plus_macro_usd_base"]
            bucket["recommended_primary_range_usd"] = {
                "low": bucket["hybrid_residential_plus_macro_usd_low"],
                "base": bucket["hybrid_residential_plus_macro_usd_base"],
                "high": bucket["hybrid_residential_plus_macro_usd_high"],
            }
    return dict(sorted(out.items()))
# ---------------------------------------------------------------------------
# Summary printing
# ---------------------------------------------------------------------------

def _fmt_usd(v: float) -> str:
    if abs(v) >= 1_000_000_000:
        return f"${v / 1_000_000_000:,.2f}B"
    if abs(v) >= 1_000_000:
        return f"${v / 1_000_000:,.2f}M"
    if abs(v) >= 1_000:
        return f"${v / 1_000:,.1f}K"
    return f"${v:,.2f}"


def _sparkline(values: List[int]) -> str:
    if not values:
        return ""
    max_v = max(values) or 1
    bars = " ......##"
    return "".join(bars[min(int(v / max_v * (len(bars) - 1)), len(bars) - 1)] for v in values)


def _fmt_range(low: float, base: float, high: float) -> str:
    return f"{_fmt_usd(low)}  |  {_fmt_usd(base)}  |  {_fmt_usd(high)}"


def print_summary(
    state_costs: Dict[str, Any],
    state_totals_obj: Dict[str, Any],
    peak_data: Dict[str, Any],
    daily_series: Dict[str, Any],
    totals: Dict[str, Any],
    n_snapshots: int,
    date_from: Optional[date],
    date_to: Optional[date],
    state_filter: Optional[Set[str]],
    outage_duration_days: float,
    ice_max_hours_recommended: float,
) -> None:
    cust_out = totals.get("customers_out_sum", 0) or 0
    cost = totals.get("recommended_primary_value_usd", 0) or 0
    range_usd = totals.get("recommended_primary_range_usd")

    print(f"\nLoss: ${cost/1e6:.1f}M", end="")
    if range_usd:
        print(f" (L/B/H: ${range_usd['low']/1e6:.1f}M / ${range_usd['base']/1e6:.1f}M / ${range_usd['high']/1e6:.1f}M)", end="")
    print(f" | {cust_out:,} cust")

    for st, s in sorted(state_costs.items()):
        if state_filter and st not in state_filter:
            continue
        print(f"  {st}: {s.get('customers_out_avg', 0):,} / ${s.get('recommended_primary_value_usd', 0)/1e6:.1f}M")


# ----------------------------
# CSV export (opt-in via --write-csv)
# ----------------------------

STATE_CSV_COLS = [
    "state",
    "customers_served_used",
    "customers_out_avg",
    "customer_hours_interrupted",
    "counties_count",
    "recommended_primary_value_usd",
    "recommended_primary_range_low_usd",
    "recommended_primary_range_base_usd",
    "recommended_primary_range_high_usd",
    "ice_direct_recommended_usd",
    "ice_direct_full_duration_proxy_usd",
    "poet_macro_gdp_loss_usd_low",
    "poet_macro_gdp_loss_usd_base",
    "poet_macro_gdp_loss_usd_high",
    "composite_upper_bound_usd_low",
    "composite_upper_bound_usd_base",
    "composite_upper_bound_usd_high",
    "recommended_primary_metric",
    "scraper_completeness_pct",
    "peak_customers_out",
    "peak_snapshot_date",
    "outage_date_from",
    "outage_date_to",
    "outage_duration_days",
]


def extract_state_row(state: str, sc: Dict[str, Any], summary: Dict[str, Any]) -> Dict[str, Any]:
    row = {"state": state}
    row["customers_served_used"] = sc.get("customers_served_used")
    row["customers_out_avg"] = sc.get("customers_out_avg")
    row["customer_hours_interrupted"] = sc.get("customer_hours_interrupted")
    row["counties_count"] = sc.get("counties_count")
    rng = sc.get("recommended_primary_range_usd", {}) or {}
    row["recommended_primary_value_usd"] = sc.get("recommended_primary_value_usd")
    row["recommended_primary_range_low_usd"] = rng.get("low")
    row["recommended_primary_range_base_usd"] = rng.get("base")
    row["recommended_primary_range_high_usd"] = rng.get("high")
    row["ice_direct_recommended_usd"] = sc.get("ice_direct_recommended_usd")
    row["ice_direct_full_duration_proxy_usd"] = sc.get("ice_direct_full_duration_proxy_usd")
    row["poet_macro_gdp_loss_usd_low"] = sc.get("poet_macro_gdp_loss_usd_low")
    row["poet_macro_gdp_loss_usd_base"] = sc.get("poet_macro_gdp_loss_usd_base")
    row["poet_macro_gdp_loss_usd_high"] = sc.get("poet_macro_gdp_loss_usd_high")
    row["composite_upper_bound_usd_low"] = sc.get("composite_upper_bound_usd_low")
    row["composite_upper_bound_usd_base"] = sc.get("composite_upper_bound_usd_base")
    row["composite_upper_bound_usd_high"] = sc.get("composite_upper_bound_usd_high")
    row["recommended_primary_metric"] = sc.get("recommended_primary_metric")
    coverage = (summary.get("state_coverage", {}) or {}).get(state, {})
    row["scraper_completeness_pct"] = coverage.get("scraper_completeness_pct")
    peak = (summary.get("peak_snapshot", {}) or {}).get(state, {})
    row["peak_customers_out"] = peak.get("customers_out")
    row["peak_snapshot_date"] = peak.get("snapshot_date")
    ingestion = summary.get("ingestion", {}) or {}
    row["outage_date_from"] = ingestion.get("date_from")
    row["outage_date_to"] = ingestion.get("date_to")
    row["outage_duration_days"] = (summary.get("params", {}) or {}).get("outage_duration_days")
    return row


COUNTY_CSV_COLS = [
    "state", "county", "county_fips", "population",
    "customers_served_used", "customers_out_avg", "customer_hours_interrupted", "affected_frac_avg",
    "recommended_primary_value_usd",
    "recommended_primary_range_low_usd", "recommended_primary_range_base_usd", "recommended_primary_range_high_usd",
    "ice_direct_recommended_usd", "ice_residential_recommended_usd",
    "ice_direct_full_duration_proxy_usd", "ice_residential_full_duration_proxy_usd",
    "ice_full_duration_commercial_usd", "ice_full_duration_industrial_usd", "ice_full_duration_residential_usd",
    "poet_macro_gdp_loss_usd_low", "poet_macro_gdp_loss_usd_base", "poet_macro_gdp_loss_usd_high",
    "composite_upper_bound_usd_low", "composite_upper_bound_usd_base", "composite_upper_bound_usd_high",
    "mix_res_share", "mix_com_share", "mix_ind_share",
    "flags", "gdp_annual_usd",
]


def extract_county_row(key: str, cd: Dict[str, Any]) -> Dict[str, Any]:
    row = {
        "state": cd.get("state", key.split("|")[0]),
        "county": cd.get("county_name_raw", key.split("|")[-1]),
        "county_fips": cd.get("county_fips"),
    }
    row["population"] = cd.get("population")
    row["customers_served_used"] = cd.get("customers_served_used")
    row["customers_out_avg"] = cd.get("customers_out_avg")
    row["customer_hours_interrupted"] = cd.get("customer_hours_interrupted")
    row["affected_frac_avg"] = cd.get("affected_frac_avg")
    rec = cd.get("recommended", {}) or {}
    rng = rec.get("primary_range_usd", {}) or {}
    row["recommended_primary_value_usd"] = rec.get("primary_value_usd")
    row["recommended_primary_range_low_usd"] = rng.get("low")
    row["recommended_primary_range_base_usd"] = rng.get("base")
    row["recommended_primary_range_high_usd"] = rng.get("high")
    ice = cd.get("ice", {}) or {}
    row["ice_direct_recommended_usd"] = ice.get("direct_recommended_usd")
    row["ice_residential_recommended_usd"] = ice.get("residential_recommended_usd")
    row["ice_direct_full_duration_proxy_usd"] = ice.get("direct_full_duration_proxy_usd")
    row["ice_residential_full_duration_proxy_usd"] = ice.get("residential_full_duration_proxy_usd")
    by_class = ice.get("full_duration_proxy_by_class_usd", {}) or {}
    row["ice_full_duration_commercial_usd"] = by_class.get("commercial")
    row["ice_full_duration_industrial_usd"] = by_class.get("industrial")
    row["ice_full_duration_residential_usd"] = by_class.get("residential")
    poet = cd.get("poet_transfer", {}) or {}
    macro = poet.get("macro_gdp_loss_usd", {}) or {}
    row["poet_macro_gdp_loss_usd_low"] = macro.get("low")
    row["poet_macro_gdp_loss_usd_base"] = macro.get("base")
    row["poet_macro_gdp_loss_usd_high"] = macro.get("high")
    diag = (cd.get("diagnostic", {}) or {}).get("composite_upper_bound_usd", {}) or {}
    row["composite_upper_bound_usd_low"] = diag.get("low")
    row["composite_upper_bound_usd_base"] = diag.get("base")
    row["composite_upper_bound_usd_high"] = diag.get("high")
    mix = cd.get("mix_customer_count_share", {}) or {}
    row["mix_res_share"] = mix.get("res")
    row["mix_com_share"] = mix.get("com")
    row["mix_ind_share"] = mix.get("ind")
    row["flags"] = "|".join(cd.get("flags", []) or [])
    row["gdp_annual_usd"] = cd.get("gdp_annual_usd")
    return row


DAILY_CSV_COLS = ["state", "date", "customers_out"]


DAILY_COST_CSV_COLS = [
    "state", "date", "customers_out",
    "ice_direct_usd", "ice_residential_usd",
    "hybrid_residential_plus_macro_usd_low",
    "hybrid_residential_plus_macro_usd_base",
    "hybrid_residential_plus_macro_usd_high",
    "weighted_ice_rate_per_customer_hour",
    "res_ice_rate_per_customer_hour",
    "mix_res_share", "mix_com_share", "mix_ind_share",
]


def get_state_mix_from_counties(cc_data: Dict[str, Any], state: str) -> Dict[str, float]:
    for key, cd in cc_data.items():
        if (cd.get("state") or "").upper() == state.upper():
            mix = cd.get("mix_customer_count_share", {}) or {}
            if mix:
                return mix
    return {}


def build_daily_cost_rows(
    state: str,
    daily_series: Dict[str, int],
    state_costs: Dict[str, Any],
    ice_rates: Dict[str, float],
    state_mix: Dict[str, float],
) -> List[Dict[str, Any]]:
    res = state_mix.get("res", 0.0)
    com = state_mix.get("com", 0.0)
    ind = state_mix.get("ind", 0.0)

    weighted_rate = res * ice_rates["res"] + com * ice_rates["com"] + ind * ice_rates["ind"]
    res_rate = res * ice_rates["res"]

    n_days = len(daily_series) or 1
    poet_per_day = {}
    for label in ("low", "base", "high"):
        val = state_costs.get(f"poet_macro_gdp_loss_usd_{label}", 0.0) or 0.0
        poet_per_day[label] = val / n_days

    rows: List[Dict[str, Any]] = []
    for date_str, customers_out in sorted(daily_series.items()):
        ice_direct = round(customers_out * weighted_rate * 24.0, 3)
        ice_res = round(customers_out * res_rate * 24.0, 3)
        rows.append({
            "state": state,
            "date": date_str,
            "customers_out": customers_out,
            "ice_direct_usd": ice_direct,
            "ice_residential_usd": ice_res,
            "hybrid_residential_plus_macro_usd_low": round(ice_res + poet_per_day["low"], 3),
            "hybrid_residential_plus_macro_usd_base": round(ice_res + poet_per_day["base"], 3),
            "hybrid_residential_plus_macro_usd_high": round(ice_res + poet_per_day["high"], 3),
            "weighted_ice_rate_per_customer_hour": round(weighted_rate, 6),
            "res_ice_rate_per_customer_hour": round(res_rate, 6),
            "mix_res_share": round(res, 6),
            "mix_com_share": round(com, 6),
            "mix_ind_share": round(ind, 6),
        })
    return rows


def write_csv_file(path: Path, cols: List[str], rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def export_csvs(
    out_dir: Path,
    county_costs: Dict[str, Any],
    state_costs: Dict[str, Any],
    summary: Dict[str, Any],
) -> None:
    """Write 4 CSV files from computed cost data."""
    state_rows = []
    county_rows = []
    daily_rows = []
    daily_cost_rows = []

    # State rows
    for st, sc in state_costs.items():
        state_rows.append(extract_state_row(st, sc, summary))

    # County rows
    for key, cd in county_costs.items():
        county_rows.append(extract_county_row(key, cd))

    # Daily customers rows
    daily_series_all = summary.get("daily_customers_out", {}) or {}
    for st, series in daily_series_all.items():
        for date_str, count in series.items():
            daily_rows.append({"state": st, "date": date_str, "customers_out": count})

    # Daily cost rows
    ice_rates = (summary.get("params", {}) or {}).get("ice_cost_per_customer_hour_usd", {}) or {}
    for st, series in daily_series_all.items():
        if not series:
            continue
        sc = state_costs.get(st, {}) or {}
        smix = get_state_mix_from_counties(county_costs, st)
        if ice_rates and smix and sc:
            daily_cost_rows.extend(build_daily_cost_rows(st, series, sc, ice_rates, smix))

    write_csv_file(out_dir / "outage_state_summary.csv", STATE_CSV_COLS, state_rows)
    print(f"  Wrote {len(state_rows):,} rows -> {out_dir / 'outage_state_summary.csv'}")

    write_csv_file(out_dir / "outage_county_summary.csv", COUNTY_CSV_COLS, county_rows)
    print(f"  Wrote {len(county_rows):,} rows -> {out_dir / 'outage_county_summary.csv'}")

    write_csv_file(out_dir / "outage_daily_customers.csv", DAILY_CSV_COLS, daily_rows)
    print(f"  Wrote {len(daily_rows):,} rows -> {out_dir / 'outage_daily_customers.csv'}")

    write_csv_file(out_dir / "outage_daily_costs.csv", DAILY_COST_CSV_COLS, daily_cost_rows)
    print(f"  Wrote {len(daily_cost_rows):,} rows -> {out_dir / 'outage_daily_costs.csv'}")

def main() -> None:
    ap = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter, description=__doc__)

    rg = ap.add_argument_group("Run-folder mode")
    rg.add_argument("--runs-dir", metavar="PATH")
    rg.add_argument("--date-from", metavar="YYYY-MM-DD")
    rg.add_argument("--date-to", metavar="YYYY-MM-DD")
    rg.add_argument("--states", metavar="ST", nargs="+")

    dg = ap.add_argument_group("Direct mode")
    dg.add_argument("--county-totals", metavar="PATH")
    dg.add_argument("--state-totals", metavar="PATH")

    rf = ap.add_argument_group("Reference files")
    rf.add_argument("--fips-ref", default=str(_DEFAULT_FIPS_REF), metavar="PATH")
    rf.add_argument("--county-gdp", default=str(_DEFAULT_COUNTY_GDP), metavar="PATH")
    rf.add_argument("--county-pop", default=str(_DEFAULT_COUNTY_POP), metavar="PATH")
    rf.add_argument("--state-mix", default=str(_DEFAULT_STATE_MIX), metavar="PATH")
    rf.add_argument("--ice-params", default=str(_DEFAULT_ICE_PARAMS), metavar="PATH")

    ap.add_argument("--out-dir", default=str(MONITOR_OUT_DIR), metavar="PATH")
    ap.add_argument("--outage-duration-days", type=float, default=1.0, metavar="N")
    ap.add_argument("--ice-max-hours-recommended", type=float, default=ICE_MAX_HOURS_RECOMMENDED_DEFAULT)
    ap.add_argument("--poet-anchor-3day-loss-frac", type=float, default=POET_ANCHOR_3DAY_FRAC_DEFAULT)
    ap.add_argument("--poet-anchor-14day-loss-frac", type=float, default=POET_ANCHOR_14DAY_FRAC_DEFAULT)
    ap.add_argument("--poet-penetration-gamma", type=float, default=POET_PENETRATION_GAMMA_DEFAULT)
    ap.add_argument("--k-gdp", type=float, default=POET_K_GDP_DEFAULT)
    ap.add_argument("--uncertainty-k-low-mult", type=float, default=0.85)
    ap.add_argument("--uncertainty-k-high-mult", type=float, default=1.15)
    ap.add_argument("--uncertainty-gamma-low-mult", type=float, default=0.85)
    ap.add_argument("--uncertainty-gamma-high-mult", type=float, default=1.15)
    ap.add_argument("--gdp-year", type=int, default=None)
    ap.add_argument("--write-csv", action="store_true", help="Export 4 CSV summary files")
    args = ap.parse_args()

    state_filter: Optional[Set[str]] = None
    if args.states:
        state_filter = {s.strip().upper() for s in args.states}

    a, b = fit_power_law_from_two_anchors(
        3.0, float(args.poet_anchor_3day_loss_frac),
        14.0, float(args.poet_anchor_14day_loss_frac),
    )

    n_snapshots = 1
    date_from_d: Optional[date] = None
    date_to_d: Optional[date] = None
    peak_data: Dict[str, Any] = {}
    daily_series: Dict[str, Any] = {}
    run_meta_info: Dict[str, Any] = {}

    if args.runs_dir:
        if not args.date_from or not args.date_to:
            ap.error("--runs-dir requires both --date-from and --date-to")
        date_from_d = date.fromisoformat(args.date_from)
        date_to_d = date.fromisoformat(args.date_to)
        snap_dirs = collect_snapshot_dirs(Path(args.runs_dir), date_from_d, date_to_d)
        county_totals_obj, state_totals_obj, n_snapshots, peak_data, daily_series = aggregate_snapshots(snap_dirs, state_filter=state_filter)
        n_county_recs = sum(len(v) for v in county_totals_obj.values())
        print(f"Scan: {len(snap_dirs)} runs, {n_county_recs} counties in {len(county_totals_obj)} states")
        run_meta_info = {
            "mode": "run_folder",
            "runs_dir": str(args.runs_dir),
            "date_from": str(date_from_d),
            "date_to": str(date_to_d),
            "n_snapshots": n_snapshots,
        }
    else:
        if not args.county_totals or not args.state_totals:
            ap.error("Supply either --runs-dir with date range or both --county-totals and --state-totals")
        county_totals_obj = read_json(Path(args.county_totals))
        state_totals_obj = read_json(Path(args.state_totals))
        if state_filter:
            county_totals_obj = {k: v for k, v in county_totals_obj.items() if k in state_filter}
            state_totals_obj = {k: v for k, v in state_totals_obj.items() if k in state_filter}
        run_meta_info = {"mode": "direct"}

    fips_map = load_fips_map(Path(args.fips_ref))
    gdp_by_fips, gdp_year_used = load_gdp_map(Path(args.county_gdp), gdp_year=args.gdp_year)
    pop_by_fips, pop_year = load_population_map(Path(args.county_pop) if args.county_pop else None)
    state_mix = load_state_mix(Path(args.state_mix))
    ice_rates = load_ice_params(Path(args.ice_params) if args.ice_params else None)

    county_universe = build_county_universe_from_fips(fips_map, pop_by_fips, state_filter)
    served_baseline = build_served_baseline_by_state(fips_map, pop_by_fips, state_totals_obj)

    cfg = ModelConfig(
        outage_duration_days=float(args.outage_duration_days),
        ice_max_hours_recommended=float(args.ice_max_hours_recommended),
        poet_a=a,
        poet_b=b,
        poet_k_gdp=float(args.k_gdp),
        poet_gamma=float(args.poet_penetration_gamma),
        ice_rates=ice_rates,
        uncertainty_k_low_mult=float(args.uncertainty_k_low_mult),
        uncertainty_k_high_mult=float(args.uncertainty_k_high_mult),
        uncertainty_gamma_low_mult=float(args.uncertainty_gamma_low_mult),
        uncertainty_gamma_high_mult=float(args.uncertainty_gamma_high_mult),
    )

    county_costs, totals = compute_county_costs(
        county_totals=county_totals_obj,
        state_totals=state_totals_obj,
        county_universe=county_universe,
        served_baseline=served_baseline,
        fips_map=fips_map,
        gdp_by_fips=gdp_by_fips,
        pop_by_fips=pop_by_fips,
        state_mix=state_mix,
        cfg=cfg,
    )
    state_costs = aggregate_state_totals(county_costs, total_hours=cfg.outage_duration_days * 24.0)

    ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    summary = {
        "schema_version": "4.1.0",
        "ts": ts,
        "methodology": {
            "design": "honest_split_framework",
            "headline_rule": {
                "outage_le_24h": "ice_direct_recommended_usd",
                "outage_gt_24h": "hybrid_residential_plus_macro_usd",
            },
            "recommended_outputs": [
                "recommended_primary_metric",
                "recommended_primary_value_usd",
                "recommended_primary_range_usd",
                "ice_direct_recommended_usd",
                "poet_macro_gdp_loss_usd_low/base/high",
                "hybrid_residential_plus_macro_usd_low/base/high",
            ],
            "diagnostic_outputs": [
                "ice_direct_full_duration_proxy_usd",
                "composite_upper_bound_usd_low/base/high",
            ],
            "notes": [
                "ICE is treated as a short-duration direct customer cost layer.",
                "POET is treated as a long-duration macroeconomic loss layer.",
                "Headlines use one primary metric only rather than summing everything into one definitive loss number.",
                "POET implementation here is a transparent transfer model anchored to the published ComEd pilot examples, not a territory-specific CGE re-calibration.",
                "Low/base/high bands vary k_gdp and penetration gamma to reflect parameter uncertainty.",
            ],
        },
        "params": {
            "outage_duration_days": cfg.outage_duration_days,
            "ice_max_hours_recommended": cfg.ice_max_hours_recommended,
            "ice_cost_per_customer_hour_usd": cfg.ice_rates,
            "ice_mix_basis": "customer_count_fractions",
            "poet_anchor_3day_loss_frac": float(args.poet_anchor_3day_loss_frac),
            "poet_anchor_14day_loss_frac": float(args.poet_anchor_14day_loss_frac),
            "poet_a": cfg.poet_a,
            "poet_b": cfg.poet_b,
            "poet_full_territory_loss_fraction": poet_full_territory_loss_fraction(cfg.outage_duration_days, cfg.poet_a, cfg.poet_b),
            "poet_full_territory_multiplier": poet_full_territory_multiplier(cfg.outage_duration_days, cfg.poet_a, cfg.poet_b),
            "poet_penetration_gamma_base": cfg.poet_gamma,
            "k_gdp_base": cfg.poet_k_gdp,
            "uncertainty": {
                "k_low_mult": cfg.uncertainty_k_low_mult,
                "k_high_mult": cfg.uncertainty_k_high_mult,
                "gamma_low_mult": cfg.uncertainty_gamma_low_mult,
                "gamma_high_mult": cfg.uncertainty_gamma_high_mult,
            },
            "denominator_policy": "population_allocated_from_state_served_reported",
        },
        "ingestion": {
            **run_meta_info,
            "n_snapshots_averaged": n_snapshots,
            "states_filtered": sorted(state_filter) if state_filter else None,
            "date_from": str(date_from_d) if date_from_d else None,
            "date_to": str(date_to_d) if date_to_d else None,
        },
        "gdp_year_used": gdp_year_used,
        "population_year": pop_year,
        "totals": totals,
        "state_totals": state_costs,
        "state_coverage": {
            st: {
                "total_customers_served_reported": rec.get("total_customers_served_reported"),
                "served_discrepancy": rec.get("served_discrepancy_avg", rec.get("served_discrepancy")),
                "out_discrepancy": rec.get("out_discrepancy_avg", rec.get("out_discrepancy")),
                "scraper_rows_with_outages": rec.get("scraper_county_rows_with_outages"),
                "scraper_rows_total_seen": rec.get("scraper_county_rows_total_seen"),
                "scraper_completeness_pct": rec.get("scraper_completeness_pct_avg"),
            }
            for st, rec in state_totals_obj.items()
            if state_filter is None or st in state_filter
        },
        "peak_snapshot": {
            st: {
                "customers_out": p["customers_out"],
                "snapshot_date": p["snapshot_date"],
                "snapshot_dir": p["snapshot_dir"],
            }
            for st, p in peak_data.items()
            if state_filter is None or st in state_filter
        },
        "daily_customers_out": {
            st: series
            for st, series in daily_series.items()
            if state_filter is None or st in state_filter
        },
    }

    out_dir = Path(args.out_dir)
    write_json(out_dir / "county_costs.json", county_costs)
    write_json(out_dir / "state_costs.json", state_costs)
    write_json(out_dir / "outage_cost_summary.json", summary)

    print(f"Wrote: cost summaries ({len(county_costs)} counties, {len(state_costs)} states)")

    print_summary(
        state_costs=state_costs,
        state_totals_obj=state_totals_obj,
        peak_data=peak_data,
        daily_series=daily_series,
        totals=totals,
        n_snapshots=n_snapshots,
        date_from=date_from_d,
        date_to=date_to_d,
        state_filter=state_filter,
        outage_duration_days=cfg.outage_duration_days,
        ice_max_hours_recommended=cfg.ice_max_hours_recommended,
    )

    if args.write_csv:
        print("Exporting CSVs...")
        export_csvs(out_dir, county_costs, state_costs, summary)


if __name__ == "__main__":
    main()
