# base_collectors/pacificorp_list_base.py

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


class BasePacifiCorpListClient(BaseOutageClient):
    """
    For PacifiCorp list*.json endpoints:
      - Rocky Mountain Power
      - Pacific Power (WA/OR/CA)

    Example:
      https://www.rockymountainpower.net/etc/pcorp/datafiles/outagemap/listID.json
    """

    def __init__(
        self,
        *,
        utility_name: str,
        region: str,
        data_url: str,
        state_code: Optional[str] = None,
        timeout_s: int = 15,
        verify_ssl: bool = True,
    ) -> None:
        self.verify_ssl = verify_ssl
        super().__init__(utility=utility_name, region=region)

        self.utility_name = utility_name
        self.data_url = data_url
        self.state_code = state_code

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
                f"PacifiCorp list.json failed: {resp.status_code} {resp.reason} body={resp.text[:300]!r}"
            )

        js = resp.json()
        if not isinstance(js, dict):
            raise RuntimeError(f"Expected dict JSON, got {type(js)}")

        return {
            "source_type": "pacificorp_list",
            "data_url": self.data_url,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "raw": js,
        }

    # ----------------- normalize -----------------

    def format_raw(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        js = raw.get("raw") or {}

        counties = js.get("counties") or []
        outage_events = self._to_int(js.get("count"))
        total_out = self._to_int(js.get("totalState"))

        last_upd = js.get("last_upd")

        records: List[Dict[str, Any]] = []

        # County-level records
        for c in counties:
            if not isinstance(c, dict):
                continue

            name = self._clean_name(c.get("countyName")) or "Unknown"

            cust_out = (
                self._to_int(c.get("custOutPlan")) +
                self._to_int(c.get("custOutUnplan"))
            )

            ev_count = (
                self._to_int(c.get("outCountPlan")) +
                self._to_int(c.get("outCountUnplan"))
            )

            records.append(
                {
                    "state": self.state_code,
                    "area_name": name,
                    "county_name": name,

                    "customers_out": cust_out,
                    "customers_served": None,
                    "outage_events": ev_count,

                    "etr": None,
                    "start_time": None,
                    "percent_customers_out": None,

                    "source_type": "pacificorp_list",
                    "geom": None,
                    "raw": c,
                    "event_key": None,
                }
            )

        return {
            "utility": self.utility,
            "region": self.region,
            "data": records,
            "total_customers_out": total_out,
            "total_customers_served": None,
            "outage_events": outage_events,
            "raw_snapshot": raw,
            "meta": {
                "source_type": "pacificorp_list",
                "data_url": self.data_url,
                "fetched_at": raw.get("fetched_at"),
                "last_update": last_upd,
                "county_count": len(records),
            },
        }

    def fetch_formatted(self) -> Dict[str, Any]:
        return self.format_raw(self.fetch_raw())
