from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


class ConEdisonClient(BaseOutageClient):
    """
    Con Edison outage snapshot client.

    Flow:
      1) GET metadata.json -> {"directory": "YYYY_MM_DD_HH_MM_SS", ...}
      2) GET {directory}/data.json
    """

    METADATA_URL = (
        "https://outagemap.coned.com/resources/data/external/"
        "interval_generation_data/metadata.json"
    )
    DATA_ROOT = (
        "https://outagemap.coned.com/resources/data/external/"
        "interval_generation_data"
    )

    def __init__(self) -> None:
        super().__init__(utility="Con Edison", region="NY")

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        # These headers match what their SPA expects and avoid some edge 403s
        s.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                "Referer": "https://outagemap.coned.com/external/default.html",
                "X-Requested-With": "XMLHttpRequest",
            }
        )
        return s

    # -------------------------
    # Fetch raw
    # -------------------------

    def fetch_raw(self) -> Any:
        # 1) metadata.json -> find latest directory
        m = self.session.get(self.METADATA_URL, timeout=30)
        m.raise_for_status()
        meta = m.json()

        directory = meta.get("directory") or meta.get("Directory")
        if not directory or not isinstance(directory, str):
            raise RuntimeError(f"ConEd metadata missing 'directory': keys={list(meta.keys())}")

        # 2) data.json for that directory
        data_url = f"{self.DATA_ROOT}/{directory}/data.json"
        r = self.session.get(data_url, timeout=30)
        r.raise_for_status()
        data = r.json()

        return {
            "directory": directory,
            "data_url": data_url,
            "metadata": meta,
            "data": data,
        }

    # -------------------------
    # Totals
    # -------------------------

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        data = (raw or {}).get("data", {}) if isinstance(raw, dict) else {}
        sfd = data.get("summaryFileData", {}) if isinstance(data, dict) else {}

        # customers out is nested: total_cust_a: { val: <int> }
        total_out = 0
        tca = sfd.get("total_cust_a")
        if isinstance(tca, dict):
            total_out = int(tca.get("val") or 0)
        else:
            # fallback if format changes
            total_out = int(sfd.get("total_cust_a") or 0)

        total_served = sfd.get("total_cust_s")
        total_served_int: Optional[int] = None
        if total_served is not None:
            try:
                total_served_int = int(total_served)
            except Exception:
                total_served_int = None

        events = sfd.get("total_outages")
        events_int: Optional[int] = None
        if events is not None:
            try:
                events_int = int(events)
            except Exception:
                events_int = None

        return int(total_out), total_served_int, events_int

    # -------------------------
    # Normalize data
    # -------------------------

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        """
        ConEd's data.json sometimes contains additional breakdown blocks (boroughs/areas).
        This method:
          - emits per-area rows if we can detect them
          - otherwise emits a single "System Total" row so downstream aggregation still works
        """
        if not isinstance(raw, dict):
            return []

        data = raw.get("data", {})
        if not isinstance(data, dict):
            return []

        sfd = data.get("summaryFileData", {})
        if not isinstance(sfd, dict):
            sfd = {}

        generated_at = sfd.get("date_generated")
        total_out, total_served, total_events = self._extract_totals(raw)

        # Try to discover an area breakdown structure (names vary across vendors)
        area_rows = self._try_extract_area_rows(data)

        if area_rows:
            # Convert discovered rows into canonical area_record
            out: List[Dict[str, Any]] = []
            for ar in area_rows:
                name = ar.get("name") or ar.get("area") or ar.get("region") or "Unknown"
                customers_out = self._to_int(ar.get("customers_out"))
                customers_served = self._to_int(ar.get("customers_served"))
                outages = self._to_int(ar.get("outage_events"))

                out.append(
                    {
                        "state": "NY",
                        "area_name": str(name),
                        "county_name": str(name),  # borough/area bucket
                        "customers_out": customers_out,
                        "customers_served": customers_served,
                        "outage_events": outages,
                        "etr": None,
                        "start_time": generated_at,  # best available global timestamp
                        "percent_customers_out": None,
                        "source_type": "vendor_area_summary",
                        "raw": ar,
                    }
                )
            return out

        # Fallback: a single total row
        return [
            {
                "state": "NY",
                "area_name": "System Total",
                "county_name": None,
                "customers_out": int(total_out),
                "customers_served": total_served,
                "outage_events": total_events,
                "etr": None,
                "start_time": generated_at,
                "percent_customers_out": None,
                "source_type": "vendor_summary",
                "raw": sfd,
            }
        ]

    # Helpers now inherited from BaseOutageClient

    def _try_extract_area_rows(self, data: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Best-effort detection for area breakdown lists.
        If ConEd ever includes borough/area summaries, they will live somewhere in data.json.
        We keep this loose to survive schema changes.
        """
        # common-ish candidates
        candidates = [
            "areaFileData",
            "area_file_data",
            "areas",
            "boroughs",
            "regions",
            "regionFileData",
        ]

        for key in candidates:
            v = data.get(key)
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                return v

            # sometimes nested like {"data":[...]} or {"rows":[...]}
            if isinstance(v, dict):
                for subkey in ("data", "rows", "items", "list"):
                    vv = v.get(subkey)
                    if isinstance(vv, list) and vv and all(isinstance(x, dict) for x in vv):
                        return vv

        # Also scan one level deep for any list-of-dicts with name-ish fields
        for _, v in data.items():
            if isinstance(v, dict):
                for _, vv in v.items():
                    if isinstance(vv, list) and vv and all(isinstance(x, dict) for x in vv):
                        # heuristic: must have some sort of name key
                        if any(("name" in x or "area" in x or "region" in x) for x in vv):
                            return vv

        return []
