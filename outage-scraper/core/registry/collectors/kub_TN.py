from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from collections import defaultdict

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


@dataclass(frozen=True)
class _KubAreaAgg:
    customers_out: int = 0
    etr: Optional[str] = None
    start_time: Optional[str] = None
    outage_events: int = 0


class KUBVendorJsonClient(BaseOutageClient):
    """
    Knoxville Utilities Board (KUB) stand-alone JSON.

    Endpoint:
      https://www.kub.org/outage-data/data.json

    Raw structure (observed):
      - electricOutageInfo: totals
      - electricOutageDetails: county/zip + customerCount
      - electricOutages: event-ish rows with reportedDateTime/estimatedRestoreTime
    """

    def __init__(self, utility="kub_TN", region="TN", data_url="https://www.kub.org/outage-data/data.json") -> None:
        super().__init__(utility=utility, region=region)
        self.data_url = data_url

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update(
            {
                "User-Agent": "poweroutage-scraper/1.0 (+https://example.invalid)",
                "Accept": "application/json,text/plain,*/*",
            }
        )
        return s

    def fetch_raw(self) -> Any:
        r = self.session.get(self.data_url, timeout=30)
        r.raise_for_status()
        return r.json()

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        info = (raw or {}).get("electricOutageInfo") or {}
        out_raw = info.get("electricCustomersWithoutPower", 0)
        served_raw = info.get("totalElectricCustomers")

        try:
            total_out = int(out_raw) if out_raw is not None else 0
        except (TypeError, ValueError):
            total_out = 0

        total_served: Optional[int]
        try:
            total_served = int(served_raw) if served_raw is not None else None
        except (TypeError, ValueError):
            total_served = None

        # Optional: count events from electricOutages (each is an outage incident)
        outages = (raw or {}).get("electricOutages") or []
        events: Optional[int]
        try:
            events = int(len(outages))
        except Exception:
            events = None

        return total_out, total_served, events

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        info = (raw or {}).get("electricOutageInfo") or {}
        served_raw = info.get("totalElectricCustomers")
        try:
            total_served = int(served_raw) if served_raw is not None else None
        except (TypeError, ValueError):
            total_served = None

        # Build county rollups from electricOutageDetails
        details = (raw or {}).get("electricOutageDetails") or []

        # Try to derive a global-ish ETR / start_time from electricOutages
        # If multiple events exist, we pick the EARLIEST non-null ETR and EARLIEST reportedDateTime as defaults.
        outages = (raw or {}).get("electricOutages") or []
        default_etr = _min_iso([o.get("estimatedRestoreTime") for o in outages])
        default_start = _min_iso([o.get("reportedDateTime") for o in outages])

        county_out = defaultdict(int)
        county_zips = defaultdict(set)

        for row in details:
            county = (row or {}).get("county") or "Unknown"
            cc = (row or {}).get("customerCount", 0)
            try:
                cc_i = int(cc)
            except (TypeError, ValueError):
                cc_i = 0

            county_out[county] += cc_i

            z = (row or {}).get("zipcode")
            if z:
                county_zips[county].add(str(z))

        records: List[Dict[str, Any]] = []
        for county, out_count in sorted(county_out.items(), key=lambda kv: kv[0]):
            # You can choose to put zip info into county_name or raw; here we keep it in raw for debugging.
            pct: Optional[float] = None
            if total_served and total_served > 0:
                pct = (out_count / total_served) * 100.0

            records.append(
                {
                    "state": "TN",  # KUB footprint is TN; adjust if you prefer None + let geo-normalizer infer.
                    "area_name": county,
                    "county_name": county,
                    "customers_out": out_count,
                    "customers_served": total_served,
                    "outage_events": None,  # county aggregation doesn't give distinct events reliably
                    "etr": default_etr,
                    "start_time": default_start,
                    "percent_customers_out": pct,
                    "source_type": "vendor_json",
                    "raw": {
                        "county": county,
                        "zipcodes": sorted(county_zips.get(county, set())),
                        "provider": "KUB",
                    },
                }
            )

        # If KUB ever returns no details, still emit a single aggregate row so downstream doesn't break.
        if not records:
            total_out, total_served2, events = self._extract_totals(raw)
            pct: Optional[float] = None
            if total_served2 and total_served2 > 0:
                pct = (total_out / total_served2) * 100.0

            records = [
                {
                    "state": "TN",
                    "area_name": "KUB Total",
                    "county_name": None,
                    "customers_out": total_out,
                    "customers_served": total_served2,
                    "outage_events": events,
                    "etr": default_etr,
                    "start_time": default_start,
                    "percent_customers_out": pct,
                    "source_type": "vendor_json",
                    "raw": {"provider": "KUB"},
                }
            ]

        return records


def _min_iso(values: List[Any]) -> Optional[str]:
    """
    Best-effort: given ISO8601-ish strings, return the earliest lexicographically
    (works for ISO8601 UTC offsets like 2026-02-22T21:00:00.000+00:00).
    """
    cleaned: List[str] = []
    for v in values:
        if isinstance(v, str) and v.strip():
            cleaned.append(v.strip())
    if not cleaned:
        return None
    return sorted(cleaned)[0]