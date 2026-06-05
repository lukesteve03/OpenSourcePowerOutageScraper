from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from core.registry.base_collectors.client_base import BaseOutageClient


class NvEnergyClient(BaseOutageClient):
    URL = "https://www.nvenergy.com/cdx_services/outage/getOutageList"

    def __init__(self) -> None:
        super().__init__(utility="NV Energy", region="NV")

    def _build_session(self):
        s = super()._build_session()
        s.headers.update(
            {
                "accept": "application/json, text/plain, application/com.nvenergy",
                "content-type": "application/json",
                "origin": "https://www.nvenergy.com",
                "referer": "https://www.nvenergy.com/outages/list-view",
                "x-cdx-custom-data": "B2C",
            }
        )
        return s

    @staticmethod
    def _unwrap_body(raw: Any) -> Dict[str, Any]:
        """
        NV returns:
          { "isSuccess": true, "ResponseBody": { ... } }
        Sometimes you might see "responseBody" in other apps;
        handle both just in case.
        """
        if not isinstance(raw, dict):
            return {}
        body = raw.get("ResponseBody") or raw.get("responseBody") or {}
        return body if isinstance(body, dict) else {}

    def fetch_raw(self) -> Any:
        r = self.session.post(self.URL, json={}, timeout=30)
        r.raise_for_status()

        txt = r.text.lstrip()

        # Strip XSSI prefix: ")]}',\n"
        if txt.startswith(")]}'"):
            # drop first line entirely (covers ")]}',\n")
            nl = txt.find("\n")
            txt = txt[nl + 1 :].lstrip() if nl != -1 else ""

        return json.loads(txt)

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        body = self._unwrap_body(raw)

        # From your preview:
        # totalNumberOfCustomers, totalNumberOfOutages, etc.
        total_out = int(body.get("totalNumberOfCustomers", 0) or 0)
        total_events = int(body.get("totalNumberOfOutages", 0) or 0)

        return (total_out, None, total_events)

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        body = self._unwrap_body(raw)

        regions = body.get("regions")
        if not isinstance(regions, list):
            return []

        out: List[Dict[str, Any]] = []

        for reg in regions:
            if not isinstance(reg, dict):
                continue

            reg_name = reg.get("region")
            counties = reg.get("counties")
            if not isinstance(counties, list):
                continue

            for c in counties:
                if not isinstance(c, dict):
                    continue

                county = (c.get("county") or "").strip() or "Unknown"
                customers_out = int(c.get("numberOfCustomers", 0) or 0)
                outage_events = int(c.get("numberOfOutages", 0) or 0)

                out.append(
                    {
                        "state": "NV",
                        "area_name": county,
                        "county_name": county,
                        "customers_out": customers_out,
                        "customers_served": None,
                        "outage_events": outage_events,
                        "etr": None,
                        "start_time": None,
                        "percent_customers_out": None,
                        "source_type": "vendor_json",
                        "raw": {"region": reg_name, **c},
                    }
                )

        return out
