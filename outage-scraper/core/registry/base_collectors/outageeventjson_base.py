from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


@dataclass(frozen=True)
class OutageEventJsonFieldMap:
    # top-level event fields
    lat: str = "Latitude"
    lng: str = "Longitude"
    off_time: str = "OffTime"
    etr: str = "ETR"
    last_updated: str = "LastUpdated"
    cause: str = "Cause"
    crew_status: str = "CrewStatus"
    slices: str = "Slices"

    # slice fields (area stats)
    affected: str = "AffectedCusts"
    county: str = "County"
    county_served: str = "CountyCusts"
    city: str = "City"
    city_served: str = "CityCusts"
    zip_code: str = "Zip"
    zip_served: str = "ZipCusts"


class BaseOutageEventJsonClient(BaseOutageClient):
    """
    For WEC-family endpoints like:
      https://www.we-energies.com/outagesummary/view/OutageEventJSON?... (returns a JSON list)

    Produces county-level area records with customers_out + customers_served.
    """

    def __init__(
        self,
        *,
        utility_name: str,
        region: str,
        data_url: str,
        state_code: Optional[str] = None,       # e.g. "WI" if you want it explicit
        field_map: Optional[Dict[str, str]] = None,
        timeout_s: int = 15,
        verify_ssl: bool = True,
    ) -> None:
        self.verify_ssl = verify_ssl
        super().__init__(utility=utility_name, region=region)

        self.utility_name = utility_name
        self.data_url = data_url
        self.state_code = state_code

        fm = field_map or {}
        self.fm = OutageEventJsonFieldMap(
            lat=fm.get("lat", "Latitude"),
            lng=fm.get("lng", "Longitude"),
            off_time=fm.get("off_time", "OffTime"),
            etr=fm.get("etr", "ETR"),
            last_updated=fm.get("last_updated", "LastUpdated"),
            cause=fm.get("cause", "Cause"),
            crew_status=fm.get("crew_status", "CrewStatus"),
            slices=fm.get("slices", "Slices"),
            affected=fm.get("affected", "AffectedCusts"),
            county=fm.get("county", "County"),
            county_served=fm.get("county_served", "CountyCusts"),
            city=fm.get("city", "City"),
            city_served=fm.get("city_served", "CityCusts"),
            zip_code=fm.get("zip_code", "Zip"),
            zip_served=fm.get("zip_served", "ZipCusts"),
        )

        self.timeout_s = int(timeout_s)

    def _build_session(self) -> requests.Session:
        return self._browser_session(verify_ssl=self.verify_ssl)

    def fetch_raw(self) -> Any:
        """Config-driven clients override or use fetch_formatted()."""
        return {}

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        """Override in your client or use format_raw()."""
        return (0, None, None)

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        """Override in your client or use format_raw()."""
        return []

    # ----------------- fetch -----------------

    def fetch_raw(self) -> Dict[str, Any]:
        resp = self.session.get(self.data_url, timeout=self.timeout_s)
        if not resp.ok:
            raise RuntimeError(
                f"OutageEventJSON failed: {resp.status_code} {resp.reason} body={resp.text[:300]!r}"
            )

        js = resp.json()
        if not isinstance(js, list):
            raise RuntimeError(f"Expected list JSON, got {type(js)}")

        return {
            "source_type": "outageeventjson",
            "data_url": self.data_url,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "events": js,
        }

    # ----------------- normalize -----------------

    def format_raw(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        events = raw.get("events") or []
        outage_events = len(events) if isinstance(events, list) else None

        # County aggregation:
        # - customers_out: sum of AffectedCusts across slices
        # - customers_served: take max CountyCusts observed for the county (not sum)
        # - outage_events: count how many distinct *events* touch the county
        by_county: Dict[str, Dict[str, Any]] = {}

        for ev in events:
            if not isinstance(ev, dict):
                continue

            slices = ev.get(self.fm.slices) or []
            if not isinstance(slices, list):
                continue

            # Track which counties appear in this event (for per-county event counts)
            touched_counties: set[str] = set()

            for sl in slices:
                if not isinstance(sl, dict):
                    continue

                county_raw = sl.get(self.fm.county)
                county = self._clean_name(county_raw) or "Unknown"
                touched_counties.add(county)

                affected = self._to_int(sl.get(self.fm.affected)) or 0
                served = self._to_int(sl.get(self.fm.county_served))  # may be None

                bucket = by_county.setdefault(
                    county,
                    {
                        "state": self.state_code,
                        "county_name": county,
                        "area_name": county,
                        "customers_out": 0,
                        "customers_served": None,
                        "outage_events": 0,  # per-county event count
                    },
                )

                bucket["customers_out"] += affected

                # served: keep the max non-null value observed (avoid double counting)
                if served is not None:
                    cur = bucket["customers_served"]
                    if cur is None or served > cur:
                        bucket["customers_served"] = served

            # increment per-county event count once per event
            for c in touched_counties:
                by_county[c]["outage_events"] += 1

        records: List[Dict[str, Any]] = []
        total_out = 0
        served_sum = 0
        served_seen = False

        for county, b in by_county.items():
            total_out += int(b.get("customers_out") or 0)

            cs = b.get("customers_served")
            if cs is not None:
                served_seen = True
                served_sum += int(cs)

            records.append(
                {
                    "state": b.get("state"),
                    "area_name": b.get("area_name"),
                    "county_name": b.get("county_name"),
                    "customers_out": int(b.get("customers_out") or 0),
                    "customers_served": b.get("customers_served"),
                    "outage_events": b.get("outage_events"),
                    "etr": None,
                    "start_time": None,
                    "percent_customers_out": (
                        (int(b["customers_out"]) / int(cs)) if cs else None
                    ),
                    "source_type": "outageeventjson",
                    "geom": None,
                    "raw": None,
                    "event_key": None,
                }
            )

        total_served = served_sum if served_seen else None

        return {
            "utility": self.utility,
            "region": self.region,
            "data": records,
            "total_customers_out": total_out,
            "total_customers_served": None,
            "outage_events": outage_events,
            "raw_snapshot": raw,
            "meta": {
                "source_type": "outageeventjson",
                "data_url": self.data_url,
                "fetched_at": raw.get("fetched_at"),
                "event_count": outage_events,
                "county_record_count": len(records),
            },
        }

    def fetch_formatted(self) -> Dict[str, Any]:
        return self.format_raw(self.fetch_raw())
