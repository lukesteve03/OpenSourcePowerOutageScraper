# core/base_collectors/outageentry_base.py

from __future__ import annotations
from typing import Any, Dict, List, Optional

from core.registry.base_collectors.client_base import BaseOutageClient


class OutageEntryBaseClient(BaseOutageClient):
    """
    OutageEntry / CFA backend.

    Requires:
        client_name (e.g. "TALLAHATCHIE")
    """

    BASE_URL = "https://www.outageentry.com/Outage/ajax/ajaxShellOut.php"

    def __init__(self, utility: str, region: str, client_name: str):
        super().__init__(utility=utility, region=region)
        self.client_name = client_name

        # Required headers
        self.session.headers.update({
            "Origin": "https://www.outageentry.com",
            "Referer": f"https://www.outageentry.com/Outage/outage.php?Client={client_name}&serviceIndex=1&openingPage=",
            "X-Requested-With": "XMLHttpRequest",
        })

    def fetch_raw(self) -> Any:
        payload = {
            "action": "get",
            "client": self.client_name,
            "target": "cfa_device_markers",
            "serviceIndex": "1",
            "port": "",
            "includePrecictions": "",
            "includeIndividual": "true",
            "includeComments": "false",
            "devicesToPolygonize": "[]",
            "dataUrl": "null",
        }

        r = self.session.post(self.BASE_URL, data=payload, timeout=20)
        r.raise_for_status()
        return r.json()

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []

        if not isinstance(raw, dict):
            return rows

        block = raw.get("0") or {}
        markers = block.get("markers") or []

        for m in markers:
            try:
                customers_out = int(m.get("consumers_affected") or 0)
            except Exception:
                customers_out = 0

            rows.append({
                "state": self.region,
                "area_name": None,
                "county_name": None,
                "customers_out": customers_out,
                "customers_served": None,
                "outage_events": 1,
                "etr": m.get("estimated_restore_time"),
                "start_time": m.get("start_date"),
                "percent_customers_out": None,
                "source_type": "vendor_ajax",
                "raw": m,
            })

        return rows

    def _extract_totals(self, raw: Any) -> tuple[int, Optional[int], Optional[int]]:
        rows = self._normalize_data(raw)
        total_out = sum(r["customers_out"] for r in rows)
        events = len(rows)
        return total_out, None, events
