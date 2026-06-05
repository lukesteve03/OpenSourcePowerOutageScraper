#!/usr/bin/env python3
from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


_COUNTY_SUFFIX_PATTERNS = [
    r"\s+COUNTY$",
    r"\s+PARISH$",
    r"\s+BOROUGH$",
    r"\s+CENSUS\s+AREA$",
    r"\s+CITY\s+AND\s+BOROUGH$",
    r"\s+MUNICIPALITY$",
    r"\s+CITY$",
]

def norm_county(name: str) -> str:
    s = (name or "").strip().upper()
    for pat in _COUNTY_SUFFIX_PATTERNS:
        s = re.sub(pat, "", s)
    s = re.sub(r"[^A-Z0-9\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s

def to_int(x: Any) -> int:
    if x is None:
        return 0
    s = str(x).strip().strip('"').replace(",", "")
    if s in ("", ".", "NA", "N/A"):
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0

def load_fips_map(fips_csv: Path) -> Dict[Tuple[str, str], str]:
    """
    (state_code, normalized_county_name) -> 5-digit county FIPS (StCnty FIPS Code)
    Input file can be city-level; we dedupe county keys.
    """
    mapping: Dict[Tuple[str, str], str] = {}
    with fips_csv.open("r", encoding="utf-8-sig", newline="") as f:
        r = csv.DictReader(f)
        if not r.fieldnames:
            raise RuntimeError("FIPS reference table has no header")
        for row in r:
            st = (row.get("State Code") or "").strip().upper()
            cty = norm_county(row.get("County Name") or "")
            fips = (row.get("StCnty FIPS Code") or "").strip()
            if not st or not cty or not fips:
                continue
            key = (st, cty)
            if key not in mapping:
                mapping[key] = fips
    return mapping

def load_state_name_to_code_from_fips_table(fips_csv: Path) -> Dict[str, str]:
    """
    From your FIPS reference table:
      "ALABAMA" -> "AL"
    """
    m: Dict[str, str] = {}
    with fips_csv.open("r", encoding="utf-8-sig", newline="") as f:
        r = csv.DictReader(f)
        for row in r:
            sname = (row.get("State Name") or "").strip().upper()
            scode = (row.get("State Code") or "").strip().upper()
            if sname and scode and sname not in m:
                m[sname] = scode
    if not m:
        raise RuntimeError("Could not build state-name->code map from FIPS reference table")
    return m

def parse_county_state(geo_area: str) -> Optional[Tuple[str, str]]:
    """
    "Autauga County, Alabama" -> ("Autauga County", "Alabama")
    """
    s = (geo_area or "").strip().strip('"')
    if "," not in s:
        return None
    left, right = s.split(",", 1)
    county = left.strip()
    state = right.strip()
    if not county or not state:
        return None
    if county.upper() == "UNITED STATES":
        return None
    return county, state

def is_year(s: str) -> bool:
    return bool(re.fullmatch(r"\d{4}", (s or "").strip()))

def main() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--pop-csv", default="us_region_data/co-est2024-pop.csv")
    ap.add_argument("--fips-ref", default="us_region_data/FIPS_Reference_Table.csv")
    ap.add_argument("--year", type=int, default=2024)
    ap.add_argument("--out", default="config/metadata/county_population_2024.json")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    pop_csv = Path(args.pop_csv)
    fips_ref = Path(args.fips_ref)
    out_path = Path(args.out)

    if not pop_csv.exists():
        raise RuntimeError(f"Population CSV not found: {pop_csv.resolve()}")
    if not fips_ref.exists():
        raise RuntimeError(f"FIPS reference CSV not found: {fips_ref.resolve()}")

    fips_map = load_fips_map(fips_ref)
    state_name_to_code = load_state_name_to_code_from_fips_table(fips_ref)

    target_year = str(args.year)

    out: Dict[str, Dict[str, Any]] = {}

    # Counters
    header_found = False
    used = 0
    skipped_parse = 0
    skipped_pop0 = 0
    missing_state_code = 0
    missing_fips = 0
    short_rows = 0
    rows_seen = 0

    # These are derived from header
    geo_i = 0
    n_years = 0
    year_offset = 0
    years: List[str] = []

    with pop_csv.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)

        # Find header row
        for row in reader:
            if not row:
                continue
            row = [c.strip().strip('"') for c in row]
            if row and row[0] == "Geographic Area" and target_year in row:
                header = row
                header_found = True
                break

        if not header_found:
            raise RuntimeError("Could not find header row (Geographic Area + target year) in population CSV")

        # Determine year columns from header
        year_cols = [c for c in header if is_year(c)]
        if not year_cols:
            raise RuntimeError(f"No year columns detected in header: {header}")
        years = year_cols
        n_years = len(years)

        if target_year not in years:
            raise RuntimeError(f"Year {target_year} not in detected years {years}")

        year_offset = years.index(target_year)

        # NOTE:
        # Your data rows are missing one of the non-year columns (the "Population Estimate ..." column),
        # so data rows have fewer columns than header. We therefore map year values to the *tail* of each row:
        #   start_year_idx = len(row) - n_years
        #   value_for_year = row[start_year_idx + year_offset]
        if args.debug:
            print("POP HEADER:", header)
            print("Detected years:", years)
            print("n_years:", n_years, "target_year:", target_year, "year_offset:", year_offset)

        # Consume remaining rows
        first_rows_sample: List[List[str]] = []
        for row in reader:
            if not row:
                continue

            rows_seen += 1
            if args.debug and len(first_rows_sample) < 5:
                first_rows_sample.append(row)

            start_year_idx = len(row) - n_years
            if start_year_idx < 1 or (start_year_idx + year_offset) >= len(row):
                short_rows += 1
                continue

            geo = row[geo_i]
            parsed = parse_county_state(geo)
            if not parsed:
                skipped_parse += 1
                continue

            county_raw, state_name_raw = parsed

            pop = to_int(row[start_year_idx + year_offset])
            if pop <= 0:
                skipped_pop0 += 1
                continue

            state_code = state_name_to_code.get(state_name_raw.strip().upper())
            if not state_code:
                missing_state_code += 1
                continue

            county_norm = norm_county(county_raw)
            fips = fips_map.get((state_code, county_norm))
            if not fips:
                missing_fips += 1
                continue

            out[fips] = {
                "population": pop,
                "state": state_code,
                "county": county_norm,
                "source": f"US Census county population estimates {target_year} (co-est2024-pop.csv)",
            }
            used += 1

            if args.debug and used <= 5:
                print("SAMPLE OK:", fips, out[fips])

        if args.debug:
            print("rows_seen:", rows_seen)
            print("first_rows_sample:", first_rows_sample)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({"schema_version": "1.0.0", "year": int(target_year), "counties": out}, indent=2, sort_keys=True),
        encoding="utf-8",
    )

    print(
        f"Wrote {out_path} counties={len(out)} used={used} "
        f"rows_seen={rows_seen} short_rows={short_rows} "
        f"skipped_parse={skipped_parse} skipped_pop0={skipped_pop0} "
        f"missing_state_code={missing_state_code} missing_fips={missing_fips}"
    )

if __name__ == "__main__":
    main()