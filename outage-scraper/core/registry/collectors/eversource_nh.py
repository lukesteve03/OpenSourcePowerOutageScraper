from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


class EversourceNHClient(BaseOutageClient):
    """
    Eversource NH (report_hampshire.json) client.

    File is an "areas tree" that ends in towns (area_name).
    We convert to county totals by mapping Town -> County and aggregating.

    Leaf schema (town):
      {
        "area_name": "ALBANY",
        "cust_a": {"val": 12},     # customers affected (out)
        "cust_s": 583,            # customers served
        "percent_out": 2.05
      }
    """

    BASE = "https://outagemap.eversource.com/resources/data/external/interval_generation_data"
    METADATA_URL = f"{BASE}/metadata.json"
    REPORT_FILENAME = "report_hampshire.json"

    # TODO: fill this with a complete NH Town -> County map.
    # Keys should match the report's uppercase town names.
    TOWN_TO_COUNTY: Dict[str, str] = {
        # Example entries (you should replace/expand):
        # "ALBANY": "Carroll",
        # "AMHERST": "Hillsborough",
        # "CONCORD": "Merrimack",
    }

    def __init__(self) -> None:
        super().__init__(utility="Eversource", region="NH")

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                "Referer": "https://outagemap.eversource.com/external/default.html",
                "X-Requested-With": "XMLHttpRequest",
            }
        )
        return s

    # --------------------
    # fetch raw
    # --------------------

    def fetch_raw(self) -> Any:
        m = self.session.get(self.METADATA_URL, timeout=30)
        m.raise_for_status()
        meta = m.json()

        directory = meta.get("directory") or meta.get("Directory")
        if not directory or not isinstance(directory, str):
            raise RuntimeError(f"Eversource metadata missing 'directory': keys={list(meta.keys())}")

        report_url = f"{self.BASE}/{directory}/{self.REPORT_FILENAME}"
        r = self.session.get(report_url, timeout=30)
        r.raise_for_status()
        report = r.json()

        return {
            "directory": directory,
            "report_url": report_url,
            "metadata": meta,
            "report": report,
        }

    # --------------------
    # totals
    # --------------------

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        # Derive totals from aggregated counties/towns.
        rows = self._compute_county_rows(raw)
        total_out = sum(int(r.get("customers_out") or 0) for r in rows)
        total_served = sum(int(r.get("customers_served") or 0) for r in rows) if rows else None
        # "events" doesn't exist in this report; you could estimate as count of leaf outages,
        # but that's not what this file is for. We'll leave it None.
        return total_out, total_served, None

    # --------------------
    # normalize data
    # --------------------

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        directory = raw.get("directory") if isinstance(raw, dict) else None
        report_url = raw.get("report_url") if isinstance(raw, dict) else None

        county_rows = self._compute_county_rows(raw)

        # Emit canonical records
        out: List[Dict[str, Any]] = []
        for r in county_rows:
            county = r["county"]
            out.append(
                {
                    "state": "NH",
                    "area_name": county,
                    "county_name": county,
                    "customers_out": int(r.get("customers_out", 0) or 0),
                    "customers_served": int(r.get("customers_served", 0) or 0),
                    "outage_events": None,
                    "etr": None,
                    "start_time": None,
                    "percent_customers_out": r.get("percent_out"),
                    "source_type": "vendor_county_agg",
                    "raw": {
                        "directory": directory,
                        "report_url": report_url,
                        # keep the per-county aggregates for debugging
                        "county_agg": r,
                    },
                }
            )

        return out

    # --------------------
    # internal: compute county rows
    # --------------------

    def _compute_county_rows(self, raw: Any) -> List[Dict[str, Any]]:
        if not isinstance(raw, dict):
            return []

        report = raw.get("report")
        if not isinstance(report, dict):
            return []

        file_data = report.get("file_data")
        if not isinstance(file_data, dict):
            return []

        areas = file_data.get("areas")
        if not isinstance(areas, list):
            return []

        # walk all leaf nodes (town records)
        leaves: List[Dict[str, Any]] = []
        for node in areas:
            self._walk_area_tree(node, leaves)

        # aggregate town -> county
        by_county: Dict[str, Dict[str, Any]] = {}

        unknown_towns: List[str] = []

        for leaf in leaves:
            town = str(leaf.get("area_name") or "").strip().upper()
            if not town:
                continue

            county = self.TOWN_TO_COUNTY.get(town)
            if not county:
                county = "UNKNOWN"
                unknown_towns.append(town)

            cust_out = self._to_int((leaf.get("cust_a") or {}).get("val") if isinstance(leaf.get("cust_a"), dict) else leaf.get("cust_a"))
            cust_served = self._to_int(leaf.get("cust_s"))
            # percent_out at leaf is town-level; county percent must be recomputed
            # from aggregated out/served.

            b = by_county.setdefault(
                county,
                {"county": county, "customers_out": 0, "customers_served": 0},
            )
            b["customers_out"] += cust_out
            b["customers_served"] += cust_served

        # compute county percent_out = out / served * 100
        rows: List[Dict[str, Any]] = []
        for county, b in by_county.items():
            served = int(b.get("customers_served") or 0)
            out = int(b.get("customers_out") or 0)
            percent = (float(out) / float(served) * 100.0) if served > 0 else None
            rows.append(
                {
                    "county": county,
                    "customers_out": out,
                    "customers_served": served,
                    "percent_out": percent,
                    # helpful debugging: which towns are unmapped
                    "unmapped_towns_sample": sorted(set(unknown_towns))[:50] if county == "UNKNOWN" else None,
                }
            )

        rows.sort(key=lambda r: int(r.get("customers_out") or 0), reverse=True)
        return rows

    def _walk_area_tree(self, node: Any, leaves_out: List[Dict[str, Any]]) -> None:
        """
        Recursively traverse the nested areas[] structure.
        Leaf nodes are the ones that have no child 'areas' list, and have 'area_name' + cust fields.
        """
        if not isinstance(node, dict):
            return

        children = node.get("areas")
        if isinstance(children, list) and children:
            for c in children:
                self._walk_area_tree(c, leaves_out)
            return

        # leaf
        if "area_name" in node:
            leaves_out.append(node)
    # Helpers now inherited from BaseOutageClient
