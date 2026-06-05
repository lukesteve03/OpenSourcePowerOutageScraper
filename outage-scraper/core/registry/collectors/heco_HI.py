from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient

import os
from dotenv import load_dotenv
load_dotenv()

class HecoOutageClient(BaseOutageClient):
    """
    Hawaiian Electric family outage API (Bearer auth).

    company param controls the map/company:
      HECO  = Oahu
      MECO  = Maui County
      HELCO = Hawaii Island
    """

    BASE_URL = "https://outagemap-api-heco.azurewebsites.net/api/v1/outages"

    def __init__(self, *, company: str, region: str, utility: str) -> None:
        self.company = company
        super().__init__(utility=utility, region=region)

    def _build_session(self) -> requests.Session:
        s = requests.Session()

        token = os.environ.get("HECO_AUTH_HEADER", "").strip()
        if not token:
            raise RuntimeError("HECO_AUTH_HEADER not set in environment")

        s.headers.update({
            "Accept": "application/json",
            "User-Agent": "PowerOutageScraper/1.0",
            "Authorization": f"Bearer {token}",
        })

        return s

    def fetch_raw(self) -> Any:
        url = f"{self.BASE_URL}?company={self.company}"
        resp = self.session.get(url, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        outages = (raw or {}).get("outages") or []
        total_out = 0

        for o in outages:
            try:
                total_out += int(o.get("totalCustomersAffected") or 0)
            except Exception:
                continue

        events = len(outages)
        return total_out, None, events

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        outages = (raw or {}).get("outages") or []
        rows: List[Dict[str, Any]] = []

        for o in outages:
            customers_out = int(o.get("totalCustomersAffected") or 0)
            outage_id = o.get("outageId")

            # affectedAreas is a list like ["Kapolei","Makakilo"]
            areas = o.get("affectedAreas") or []
            if isinstance(areas, list) and areas:
                area_name = ", ".join([str(a) for a in areas if a])
            else:
                area_name = "Unknown"

            rows.append(
                {
                    "state": "HI",
                    "area_name": area_name,
                    "county_name": None,  # not provided
                    "customers_out": customers_out,
                    "customers_served": None,
                    "outage_events": 1,
                    "etr": o.get("estimatedRestoreTime"),
                    "start_time": o.get("outageStartTime"),
                    "percent_customers_out": None,
                    "source_type": f"heco_api_v1_{self.company.lower()}",
                    "raw": {
                        "outageId": outage_id,
                        "company": o.get("company"),
                        "outageStatus": o.get("outageStatus"),
                        "outageCause": o.get("outageCause"),
                        "lastUpdated": o.get("lastUpdated"),
                        "completedTime": o.get("completedTime"),
                        "affectedAreas": areas,
                        "geometry": o.get("geometry"),
                        "centerPoint": o.get("centerPoint"),
                    },
                }
            )

        return rows
