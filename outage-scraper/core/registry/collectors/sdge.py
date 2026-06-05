# collectors/sdge.py
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


@dataclass(frozen=True)
class SDGEEndpoints:
    # Note: SDGE uses a cache-busting query param "t" (epoch seconds). Optional.
    locations_json: str = "https://www.sdge.com/residential/customer-service/outage-center/outage-map-locations-json"


class SanDiegoGasElectricClient(BaseOutageClient):
    """
    SDG&E outage locations JSON.

    Raw shape:
      { "locations": [ { ... "customerOut": int, "community": str, "startTime": str, "estRestTime": str, ... }, ... ] }
    """

    def __init__(
        self,
        *,
        utility: str = "San Diego Gas & Electric",
        region: str = "CA",
        endpoints: SDGEEndpoints = SDGEEndpoints(),
        timeout_s: int = 20,
    ) -> None:
        super().__init__(utility=utility, region=region)
        self.endpoints = endpoints
        self.timeout_s = timeout_s

    def fetch_raw(self) -> Any:
        # cache-buster: epoch seconds; if omitted SDGE still usually returns data.
        t = str(int(datetime.now(timezone.utc).timestamp()))
        url = f"{self.endpoints.locations_json}?t={t}"

        r = self.session.get(url, timeout=self.timeout_s)
        r.raise_for_status()
        return r.json()

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        locations = []
        if isinstance(raw, dict):
            locations = raw.get("locations") or []

        if not isinstance(locations, list):
            locations = []

        total_out = 0
        for loc in locations:
            if not isinstance(loc, dict):
                continue
            try:
                total_out += int(loc.get("customerOut", 0) or 0)
            except Exception:
                pass

        outage_events = len(locations)
        total_served = None  # not present in this feed
        return total_out, total_served, outage_events

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        locations = []
        if isinstance(raw, dict):
            locations = raw.get("locations") or []

        if not isinstance(locations, list):
            return []

        rows: List[Dict[str, Any]] = []
        for loc in locations:
            if not isinstance(loc, dict):
                continue

            # "community" is the closest thing to an area label in this feed
            area_name = (loc.get("community") or "").strip() or "Unknown"

            # Canonical fields
            customers_out = 0
            try:
                customers_out = int(loc.get("customerOut", 0) or 0)
            except Exception:
                customers_out = 0

            start_time = loc.get("startTime")  # e.g. "Jan 28 at 09:32 AM" (localized string)
            etr = loc.get("estRestTime")       # e.g. "Jan 28 at 12:30 PM" (localized string)

            rows.append(
                {
                    "state": self.region,
                    "area_name": area_name,
                    "county_name": None,          # not provided
                    "customers_out": customers_out,
                    "customers_served": None,     # not provided
                    "outage_events": 1,           # each location is one outage event
                    "etr": etr,
                    "start_time": start_time,
                    "percent_customers_out": None,
                    "source_type": "vendor_json",
                    "raw": loc,                   # keep full record for debugging
                }
            )

        return rows
