# core/collectors/vendor_json/idaho_power.py

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from core.registry.base_collectors.client_base import BaseOutageClient


class IdahoPowerClient(BaseOutageClient):
    """
    Idaho Power Company outage collector.

    Source:
      https://apiedge.idahopower.com/api/Outage/GetCurrentOutageInformation
    """

    DATA_URL = "https://apiedge.idahopower.com/api/Outage/GetCurrentOutageInformation"

    def __init__(self) -> None:
        super().__init__(utility="Idaho Power Company", region="ID")

    def fetch_raw(self) -> Any:
        r = self.session.get(self.DATA_URL, timeout=30)
        r.raise_for_status()
        return r.json()

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        obj = raw.get("object") if isinstance(raw, dict) else None
        if not isinstance(obj, dict):
            return (0, None, None)

        outages = obj.get("outages")
        total_affected = obj.get("totalCustomersAffected")

        total_out = self._to_int(total_affected)

        # fallback if totalCustomersAffected missing/0
        if total_out <= 0 and isinstance(outages, list):
            total_out = sum(
                self._to_int(o.get("omsCustomerCount"))
                for o in outages
                if isinstance(o, dict)
            )

        outage_events = len(outages) if isinstance(outages, list) else 0

        # served not provided here (use override file if you have it)
        return (max(total_out, 0), None, outage_events if outage_events > 0 else None)

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        obj = raw.get("object") if isinstance(raw, dict) else None
        outages = obj.get("outages") if isinstance(obj, dict) else None
        if not isinstance(outages, list) or not outages:
            return []

        rows: List[Dict[str, Any]] = []

        for o in outages:
            if not isinstance(o, dict):
                continue

            customers_out = self._to_int(o.get("omsCustomerCount"))
            start_time = self._to_iso_or_none(o.get("omsOutageStartDate"))
            etr = self._to_iso_or_none(o.get("omsEstimatedOutageRestorationDate"))

            # Idaho Power is single-state; keep this simple and stable:
            state_code = self._extract_state_code(o) or "ID"

            # county: outageCounty is typically a list like [{"outageCountyName":"ADA"}]
            areas = self._extract_names(o.get("outageCounty"), "outageCountyName")

            # fallback to city if county missing
            if not areas:
                areas = self._extract_names(o.get("outageCity"), "outageCityName")

            if not areas:
                areas = ["Unknown"]

            for area in areas:
                rows.append(
                    {
                        "state": state_code,
                        "area_name": area,
                        "county_name": area,  # let aggregation/geo_normalization refine if desired
                        "customers_out": customers_out,
                        "customers_served": None,
                        "outage_events": 1,
                        "etr": etr,
                        "start_time": start_time,
                        "percent_customers_out": None,
                        "source_type": "vendor_json",
                        "raw": o,
                    }
                )

        return rows  # Helpers now inherited from BaseOutageClient

    def _extract_state_code(self, outage: Dict[str, Any]) -> Optional[str]:
        # outageState is often like [{"outageStateName":"IDAHO"}]
        names = self._extract_names(outage.get("outageState"), "outageStateName")
        if not names:
            return "ID"

        up = names[0].strip().upper()
        if up in ("ID", "IDAHO"):
            return "ID"
        # if they ever return a 2-letter code, keep it
        if len(up) == 2 and up.isalpha():
            return up
        # otherwise, default to ID (utility footprint)
        return "ID"

    @staticmethod
    def _extract_names(v: Any, key: str) -> List[str]:
        if not isinstance(v, list):
            return []
        out: List[str] = []
        for item in v:
            if not isinstance(item, dict):
                continue
            name = item.get(key)
            if name is None:
                continue
            s = str(name).strip()
            if s:
                out.append(s)

        # de-dupe while preserving order
        seen = set()
        uniq: List[str] = []
        for s in out:
            if s in seen:
                continue
            seen.add(s)
            uniq.append(s)
        return uniq
