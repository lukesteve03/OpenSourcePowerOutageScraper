from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


class MlgwTNClient(BaseOutageClient):
    DATA_URL = "https://outagemap.mlgw.org/geojson.php"

    def __init__(self) -> None:
        super().__init__(utility="Memphis Light, Gas & Water Division", region="TN")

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

    @staticmethod
    def _clean_str(v: Any) -> Optional[str]:
        if v is None:
            return None
        s = str(v).strip()
        return s if s else None

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        features = (raw or {}).get("features") or []
        total_out = 0

        for feat in features:
            props = (feat or {}).get("properties") or {}
            total_out += self._to_int(props.get("CUR_CUST_AFF"))

        return total_out, None, len(features)

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        features = (raw or {}).get("features") or []
        rows: List[Dict[str, Any]] = []

        for feat in features:
            props = (feat or {}).get("properties") or {}
            geom = (feat or {}).get("geometry") or {}

            outage_no = props.get("OUTAGE_NO")  # primary id
            customers_out = self._to_int(props.get("CUR_CUST_AFF"))

            # IMPACT is like "Half a Block", "A Neighborhood"
            impact = self._clean_str(props.get("IMPACT")) or "Unknown"
            status = self._clean_str(props.get("STATUS"))
            cause = self._clean_str(props.get("OUT_CAUSE"))

            # Times (not ISO, but fine as strings in your schema)
            start_time = self._clean_str(props.get("TIME_STAMP"))
            etr = self._clean_str(props.get("EST_REPAIR_TIME"))

            # Build a stable label
            area_name = impact
            if outage_no is not None:
                area_name = f"{impact} (outage {outage_no})"

            # GeoJSON point coords: [lon, lat]
            coords = geom.get("coordinates") if isinstance(geom, dict) else None

            rows.append(
                {
                    "state": "TN",
                    "area_name": area_name,
                    "county_name": "Shelby",
                    "customers_out": customers_out,
                    "customers_served": None,
                    "outage_events": 1,
                    "etr": etr,
                    "start_time": start_time,
                    "percent_customers_out": None,
                    "source_type": "mlgw_geojson",
                    "raw": {
                        "OUTAGE_NO": outage_no,
                        "DURATION": self._clean_str(props.get("DURATION")),
                        "IMPACT": impact,
                        "STATUS": status,
                        "OUT_CAUSE": cause,
                        "TIME_STAMP": start_time,
                        "EST_REPAIR_TIME": etr,
                        "CUR_CUST_AFF": customers_out,
                        "geometry": geom,
                        "coordinates": coords,
                        "feature_id": feat.get("id"),
                    },
                }
            )

        return rows
