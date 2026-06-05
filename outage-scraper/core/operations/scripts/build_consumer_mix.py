#!/usr/bin/env python3
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from typing import Dict, Any, List, Optional


def to_int(x: Any) -> int:
    if x is None:
        return 0
    s = str(x).strip()
    if s in ("", ".", "NA", "N/A", "nan"):
        return 0
    s = s.replace(",", "")
    try:
        return int(float(s))
    except ValueError:
        return 0


def find_header_row(rows: List[List[str]], required: List[str]) -> int:
    """
    Find the row index that contains all required column names.
    Your file typically has:
      row 0: "Utility Characteristics,..."
      row 1: sector groupings
      row 2: actual column names like "Data Year", "Utility Number", ..., "Count", ...
    """
    req = [r.strip() for r in required]
    for i, r in enumerate(rows[:10]):  # header is always near top
        cols = [c.strip() for c in r]
        if all(any(c == want for c in cols) for want in req):
            return i
    raise RuntimeError(f"Could not find header row containing: {required}")


def build_state_mix_csv(
    csv_path: str | Path,
    out_path: str | Path,
    year: int = 2024,
    require_service_type: str = "Bundled",
) -> None:
    csv_path = Path(csv_path)
    out_path = Path(out_path)

    # Read first ~10 rows to detect header position
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        preview = []
        for _ in range(10):
            try:
                preview.append(next(reader))
            except StopIteration:
                break

    header_idx = find_header_row(preview, required=["Data Year", "Service Type", "State", "Count"])

    # Now read file again, skipping rows before the real header
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        for _ in range(header_idx):
            next(reader, None)

        header = [h.strip() for h in next(reader)]
        # Find base columns by name
        def idx(name: str) -> int:
            try:
                return header.index(name)
            except ValueError:
                raise RuntimeError(f"Missing column '{name}' in header: {header}")

        i_year = idx("Data Year")
        i_svc = idx("Service Type")
        i_state = idx("State")

        # Sector "Count" columns are repeated. In this EIA file they appear in this order:
        # Residential: Revenues, Sales, Count
        # Commercial : Revenues, Sales, Count
        # Industrial : Revenues, Sales, Count
        # Transportation: Revenues, Sales, Count
        # Total: Revenues, Sales, Count
        #
        # The header only says "Count" for each, so we locate all "Count" indices,
        # then select 0=res, 1=com, 2=ind, 3=trans, 4=total.
        count_indices = [i for i, h in enumerate(header) if h == "Count"]
        if len(count_indices) < 5:
            raise RuntimeError(
                f"Expected at least 5 'Count' columns (res/com/ind/trans/total), found {len(count_indices)}.\n"
                f"Count indices: {count_indices}\nHeader: {header}"
            )

        i_res = count_indices[0]
        i_com = count_indices[1]
        i_ind = count_indices[2]
        # i_trans = count_indices[3]  # unused
        # i_total = count_indices[4]  # optional check

        sums: Dict[str, Dict[str, int]] = {}

        for row in reader:
            if not row or len(row) < max(i_ind, i_state, i_svc, i_year) + 1:
                continue

            row_year = to_int(row[i_year])
            if row_year != year:
                continue

            svc = row[i_svc].strip()
            if require_service_type and svc != require_service_type:
                continue

            st = row[i_state].strip()
            if not st:
                continue

            res = to_int(row[i_res])
            com = to_int(row[i_com])
            ind = to_int(row[i_ind])

            d = sums.setdefault(st, {"res": 0, "com": 0, "ind": 0})
            d["res"] += res
            d["com"] += com
            d["ind"] += ind

    # Build output with shares + raw totals
    states_out: Dict[str, Dict[str, Any]] = {}
    for st, d in sorted(sums.items()):
        total = d["res"] + d["com"] + d["ind"]
        if total <= 0:
            continue
        states_out[st] = {
            "res": round(d["res"] / total, 6),
            "com": round(d["com"] / total, 6),
            "ind": round(d["ind"] / total, 6),
            "customers_total": total,
            "customers_res": d["res"],
            "customers_com": d["com"],
            "customers_ind": d["ind"],
            "source": f"EIA861 Sales_Ult_Cust {year} (Service Type={require_service_type})",
        }

    payload = {
        "schema_version": "1.0.0",
        "year": year,
        "service_type_filter": require_service_type,
        "states": states_out,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, sort_keys=True))
    print(f"Wrote {out_path} with {len(states_out)} states.")


if __name__ == "__main__":
    build_state_mix_csv(
        csv_path="./us_region_data/Sales_Ult_Cust_2024.csv",
        out_path="./config/metadata/state_customer_mix_2024.json",
        year=2024,
        require_service_type="Bundled",
    )