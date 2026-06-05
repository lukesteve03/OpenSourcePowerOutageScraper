# collectors/fpl.py

from __future__ import annotations

from typing import Any, Dict, List, Optional

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


BASE_URL = "https://www.fplmaps.com/customer/outage/CountyOutages.json"


class FPLClient(BaseOutageClient):
    """
    Florida Power & Light county-level outages.

    Raw shape (simplified):

        {
          "outages": [
            {
              "County Name": "Nassau",
              "Customers Out": "0",
              "Customers Served": "31,584",
              ...
            },
            ...
          ]
        }
    """

    def __init__(self) -> None:
        super().__init__(utility="Florida Power & Light", region="FL")

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/123.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.fplmaps.com/",
            "Origin": "https://www.fplmaps.com",
        })
        return s

    # ---------- BaseOutageClient hooks ----------

    def fetch_raw(self) -> Dict[str, Any]:
        resp = self.session.get(BASE_URL, timeout=10)
        if not resp.ok:
            raise RuntimeError(
                f"FPL request failed: {resp.status_code} {resp.reason} "
                f"body={resp.text[:300]!r}"
            )
        return resp.json()

    def _extract_totals(
        self, raw: Dict[str, Any]
    ) -> tuple[int, Optional[int], Optional[int]]:
        outages = raw.get("outages", []) or []

        total_out = 0
        total_served = 0

        for row in outages:
            total_out += self._to_int(row.get("Customers Out"))

            served_raw = row.get("Customers Served")
            total_served += self._to_int(served_raw)


            # FPL endpoint does not expose "number of outage events" at this level,
            # so we leave outage_events as None.
            outage_events: Optional[int] = None

        return total_out, total_served or None, outage_events

    def _normalize_data(self, raw: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Convert each county row to an area_record.
        """
        outages = raw.get("outages", []) or []
        records: List[Dict[str, Any]] = []

        for row in outages:
            county = row.get("County Name") or "Unknown"

            customers_out = self._to_int(row.get("Customers Out"))

            served_raw = row.get("Customers Served")
            customers_served = self._to_int(served_raw) if served_raw is not None else None


            record: Dict[str, Any] = {
                "state": "FL",
                "area_name": county,
                "county_name": county,

                "customers_out": customers_out,
                "customers_served": customers_served,
                "outage_events": None,   # unknown per-county event count

                "etr": None,             # FPL county summary doesn't include ETR per-county
                "start_time": None,
                "percent_customers_out": None,

                "source_type": "vendor_json",

                "raw": row,
            }

            records.append(record)

        return records
