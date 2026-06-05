from __future__ import annotations

from typing import Any, Dict, List, Optional

from core.registry.base_collectors.client_base import BaseOutageClient


class SaltRiverProjectClient(BaseOutageClient):
    """
    Salt River Project (SRP) - standalone client (baked config).

    Source:
      https://myaccount.srpnet.com/myaccountapi/api/outages/getall

    Raw: JSON list of outages:
      - latitude / longitude
      - numberCustomersAffected
      - outageProblem
      - isMaintenanceOutage
      - estimatedRestorationTime (ISO)
      - outageBegan (ISO)
      - outageId
      - crossRoadText
    """

    # ---- baked identity ----
    CLIENT_ID = "srp_AZ"
    UTILITY = "Salt River Project"
    REGION = "AZ"
    STATE = "AZ"

    DATA_URL = "https://myaccount.srpnet.com/myaccountapi/api/outages/getall"

    def __init__(self) -> None:
        super().__init__(utility=self.UTILITY, region=self.REGION)

    def fetch_raw(self) -> Any:
        r = self.session.get(self.DATA_URL, timeout=25)
        r.raise_for_status()
        return r.json()

    def _extract_totals(self, raw: Any) -> tuple[int, Optional[int], Optional[int]]:
        """
        Returns: (total_customers_out, total_customers_served, outage_events)

        SRP does not provide a served total; we keep it None.
        """
        if not isinstance(raw, list):
            return 0, None, None

        total_out = 0
        for rec in raw:
            if isinstance(rec, dict):
                total_out += self._to_int(rec.get("numberCustomersAffected"))

        events = len([r for r in raw if isinstance(r, dict)])
        return total_out, None, events

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        if not isinstance(raw, list):
            return rows

        for rec in raw:
            if not isinstance(rec, dict):
                continue

            rows.append(
                {
                    "state": self.STATE,
                    # not a county/city; still a useful "area label" bucket
                    "area_name": rec.get("crossRoadText") or "Unknown",
                    "county_name": None,
                    "customers_out": self._to_int(rec.get("numberCustomersAffected")),
                    "customers_served": None,
                    "outage_events": 1,
                    "etr": rec.get("estimatedRestorationTime"),
                    "start_time": rec.get("outageBegan"),
                    "percent_customers_out": None,
                    "source_type": "vendor_json",
                    "raw": rec,
                }
            )

        return rows
