

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


class GreenMountainPowerVTClient(BaseOutageClient):
    DATA_URL = (
        "https://api.greenmountainpower.com/api/v2/outages/incidents"
        "?active=true&format=geojson"
    )

    def __init__(self) -> None:
        super().__init__(
            utility="Green Mountain Power",
            region="VT",
        )


    def _build_session(self) -> requests.Session:
        s = requests.Session()
        # Lightly “browser-like” to reduce odds of being blocked.
        s.headers.update(
            {
                "Accept": "application/json",
                "User-Agent": "PowerOutageScraper/1.0 (+https://github.com/your-org/your-repo)",
            }
        )
        return s

    def fetch_raw(self) -> Any:
        resp = self.session.get(self.DATA_URL, timeout=30)
        if resp.status_code == 404:
            return {"type": "FeatureCollection", "features": []}

        resp.raise_for_status()

        if resp.status_code == 204 or not resp.content:
            return {"type": "FeatureCollection", "features": []}

        return resp.json()

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        features = (raw or {}).get("features") or []
        total_out = 0
        events = 0

        for feat in features:
            props = (feat or {}).get("properties") or {}
            # only count active incidents if field exists; otherwise count all
            if "active" in props and not props.get("active"):
                continue

            total_out += int(props.get("customers_affected") or 0)
            events += 1

        return total_out, None, events

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        features = (raw or {}).get("features") or []
        out: List[Dict[str, Any]] = []

        for feat in features:
            props = (feat or {}).get("properties") or {}
            if "active" in props and not props.get("active"):
                continue

            customers_out = int(props.get("customers_affected") or 0)

            town = props.get("town")
            street = props.get("street")
            # Prefer town; optionally include street to make event labels less ambiguous
            area_name = town or "Unknown"
            if street and town:
                area_name = f"{town} - {street}"

            county = props.get("county")
            etr = props.get("etor")  # already ISO8601-like in sample

            incident_id = props.get("incident_id") or feat.get("id")

            # Optional: location for debugging / mapping
            geom = (feat or {}).get("geometry") or {}
            coords = geom.get("coordinates")  # [lon, lat] for Point

            out.append(
                {
                    "state": "VT",
                    "area_name": area_name,
                    "county_name": county,
                    "customers_out": customers_out,
                    "customers_served": None,
                    "outage_events": 1,
                    "etr": etr,
                    "start_time": None,  # not provided (only "age" / labels)
                    "percent_customers_out": None,
                    "source_type": "gmp_geojson_incidents",
                    "raw": {
                        "incident_id": incident_id,
                        "properties": props,
                        "geometry": geom,
                        "coordinates": coords,
                    },
                }
            )

        return out
