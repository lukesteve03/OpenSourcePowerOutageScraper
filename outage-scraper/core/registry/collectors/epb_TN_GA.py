from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


class EpbChattanoogaClient(BaseOutageClient):
    DATA_URL = "https://api.epb.com/web/api/v1/outages/power/incidents"

    def __init__(self) -> None:
        super().__init__(utility="Electric Power Board of Chattanooga", region="TN_GA")

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update(
            {
                "Accept": "application/json",
                "User-Agent": "PowerOutageScraper/1.0",
            }
        )
        return s

    def fetch_raw(self) -> Any:
        resp = self.session.get(self.DATA_URL, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        summary = (raw or {}).get("summary") or {}

        # Prefer summary totals if present
        total_out = 0
        events = 0

        for bucket_name in ("outage_reported", "repair_in_progress"):
            bucket = summary.get(bucket_name) or {}
            total_out += self._to_int(bucket.get("customer_qty"))
            events += self._to_int(bucket.get("incident_qty"))

        # Fallback: sum outage_points if summary absent/zero
        if total_out == 0 and isinstance((raw or {}).get("outage_points"), list):
            pts = raw.get("outage_points") or []
            total_out = sum(self._to_int(p.get("customer_qty")) for p in pts if isinstance(p, dict))
            events = len([p for p in pts if isinstance(p, dict)])

        return total_out, None, events

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []

        # Use district_metrics if available (stable areas)
        district_metrics = (raw or {}).get("district_metrics") or []
        if isinstance(district_metrics, list) and district_metrics:
            for dm in district_metrics:
                if not isinstance(dm, dict):
                    continue

                district = str(dm.get("district") or "Unknown").strip() or "Unknown"

                for status_key in ("outage_reported", "repair_in_progress"):
                    bucket = dm.get(status_key)
                    if not isinstance(bucket, dict):
                        continue

                    cust = self._to_int(bucket.get("customer_qty"))
                    inc = self._to_int(bucket.get("incident_qty"))

                    # Skip empty buckets
                    if cust == 0 and inc == 0:
                        continue

                    rows.append(
                        {
                            "state": "TN_GA",
                            "area_name": district,
                            "county_name": None,
                            "customers_out": cust,
                            "customers_served": None,
                            "outage_events": inc if inc > 0 else 1,
                            "etr": None,
                            "start_time": None,
                            "percent_customers_out": None,
                            "source_type": "epb_incidents_district_metrics",
                            "raw": {
                                "district": district,
                                "status_bucket": status_key,
                                "customer_qty": cust,
                                "incident_qty": inc,
                            },
                        }
                    )

            return rows

        # Fallback: use outage_points (less “named” but still works)
        pts = (raw or {}).get("outage_points") or []
        if isinstance(pts, list):
            for p in pts:
                if not isinstance(p, dict):
                    continue
                cust = self._to_int(p.get("customer_qty"))
                lat = p.get("latitude")
                lon = p.get("longitude")
                status = p.get("incident_status")

                rows.append(
                    {
                        "state": "TN_GA",
                        "area_name": f"EPB incident ({status})",
                        "county_name": None,
                        "customers_out": cust,
                        "customers_served": None,
                        "outage_events": 1,
                        "etr": None,
                        "start_time": None,
                        "percent_customers_out": None,
                        "source_type": "epb_incidents_points",
                        "raw": {
                            "incident_status": status,
                            "customer_qty": cust,
                            "crew_qty": p.get("crew_qty"),
                            "latitude": lat,
                            "longitude": lon,
                        },
                    }
                )

        return rows
