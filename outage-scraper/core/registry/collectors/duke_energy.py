# collectors/duke_energy.py

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv
import requests

from core.registry.base_collectors.client_base import BaseOutageClient


BASE_URL = "https://prod.apigee.duke-energy.app/outage-maps/v1/counties"

# Duke outage jurisdictions:
# DEC = Carolinas, DEF = Florida, DEI = Indiana, DEM = Ohio+Kentucky (combined)
DUKE_JURISDICTIONS = ["DEC", "DEF", "DEI", "DEM"]
DUKE_JURISDICTION_TO_REGION: Dict[str, str] = {
    "DEC": "NC_SC",
    "DEF": "FL",
    "DEI": "IN",
    "DEM": "OH_KY",
}


class DukeEnergyClient(BaseOutageClient):
    """
    Duke counties endpoint returns one record per county ("area of interest"),
    including customersServed and a summary with outage counts.

    We normalize each county into an area_record.
    """

    def __init__(self, jurisdiction: str):
        if jurisdiction not in DUKE_JURISDICTIONS:
            raise ValueError(f"Invalid Duke jurisdiction '{jurisdiction}'")

        load_dotenv()

        self.auth_header = os.getenv("DUKE_AUTH_HEADER")
        if not self.auth_header:
            raise RuntimeError(
                "DUKE_AUTH_HEADER not set. Put it in a .env file like:\n"
                "DUKE_AUTH_HEADER=Basic your_token_here"
            )

        self.jurisdiction = jurisdiction

        # IMPORTANT: normalize region here, once.
        region = DUKE_JURISDICTION_TO_REGION.get(jurisdiction, jurisdiction)

        # BaseOutageClient metadata
        super().__init__(utility="Duke Energy", region=region)

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/123.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en-US,en;q=0.9",
                "Origin": "https://outagemap.duke-energy.com",
                "Referer": "https://outagemap.duke-energy.com/",
                "Authorization": self.auth_header,
            }
        )
        return s

    # ---------- BaseOutageClient hooks ----------

    def fetch_raw(self) -> Dict[str, Any]:
        """
        Return the raw JSON dict from Duke for this jurisdiction.
        Expected shape: { "data": [ {...county...}, {...county...}, ... ] }
        """
        resp = self.session.get(
            BASE_URL,
            params={"jurisdiction": self.jurisdiction},
            timeout=10,
        )

        if not resp.ok:
            raise RuntimeError(
                f"Duke {self.jurisdiction} failed: "
                f"{resp.status_code} {resp.reason} body={resp.text[:300]!r}"
            )

        return resp.json()

    def _extract_totals(self, raw: Dict[str, Any]) -> Tuple[int, Optional[int], Optional[int]]:
        """
        Totals across counties.
        - customers_out: sum of per-county 'maxCustomersAffected' (or override)
        - customers_served: sum of per-county customersServed (or override)
        - outage_events: sum of per-county activeEventsCount
        """
        counties = raw.get("data", []) or []

        total_out = 0
        total_served = 0
        total_events = 0

        for c in counties:
            summary = (c.get("areaOfInterestSummary") or {})

            served = c.get("customersServedOverride")
            if served is None:
                served = c.get("customersServed")

            out = c.get("customersAffectedOverride")
            if out is None:
                out = summary.get("maxCustomersAffected")

            events = summary.get("activeEventsCount")

            try:
                total_served += int(served or 0)
            except (TypeError, ValueError):
                pass
            try:
                total_out += int(out or 0)
            except (TypeError, ValueError):
                pass
            try:
                total_events += int(events or 0)
            except (TypeError, ValueError):
                pass

        return total_out, total_served, total_events

    def _normalize_data(self, raw: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Convert each county record into an area_record.
        """
        counties = raw.get("data", []) or []
        records: List[Dict[str, Any]] = []

        # region is already normalized in __init__
        region = getattr(self, "region", None)  # BaseOutageClient typically sets this

        for c in counties:
            summary = (c.get("areaOfInterestSummary") or {})

            served = c.get("customersServedOverride")
            if served is None:
                served = c.get("customersServed")

            out = c.get("customersAffectedOverride")
            if out is None:
                out = summary.get("maxCustomersAffected")

            events = summary.get("activeEventsCount")

            try:
                customers_served = int(served or 0)
            except (TypeError, ValueError):
                customers_served = 0

            try:
                customers_out = int(out or 0)
            except (TypeError, ValueError):
                customers_out = 0

            try:
                outage_events = int(events or 0)
            except (TypeError, ValueError):
                outage_events = 0

            state = c.get("state")  # <-- comes directly from endpoint
            county_name = c.get("countyName")
            area_name = c.get("areaOfInterestName") or (
                f"{state} - {county_name}" if state and county_name else None
            )

            record: Dict[str, Any] = {
                "state": state,
                "region": region,  # <-- put normalized region into each record (optional but helpful)
                "area_name": area_name,
                "county_name": county_name,
                "customers_out": customers_out,
                "customers_served": customers_served,
                "outage_events": outage_events,

                # ETR-ish fields
                "etr": summary.get("latestRestorationDate"),
                "start_time": summary.get("firstReportedDate"),
                "percent_customers_out": (customers_out / customers_served) if customers_served else None,

                "source_type": "vendor_counties",
                "raw": c,
            }

            records.append(record)

        return records
