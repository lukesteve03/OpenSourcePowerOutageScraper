from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from core.registry.base_collectors.client_base import BaseOutageClient


class PPLElectricPAClient(BaseOutageClient):
    """
    PPL Electric (PA) tabular outage feed.

    Endpoint:
      https://omap.prod.pplweb.com/OMAP/api/Omap/Outage/Tabular?opco=PA

    Notes:
      - total customers out: raw["nc"] (string int)
      - outage events: raw["oc"] (string int)
      - county rows in raw["data"] with:
          nm (county name), nc (affected), tc (served), po (% out string), mun (muni list)
    """

    URL = "https://omap.prod.pplweb.com/OMAP/api/Omap/Outage/Tabular?opco=PA"

    def __init__(self, url: str = URL) -> None:
        super().__init__(utility="PPL Electric Utilities", region="PA")
        self.url = url

    def fetch_raw(self) -> Any:
        r = self.session.get(self.url, timeout=30)
        r.raise_for_status()
        return r.json()

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        if not isinstance(raw, dict):
            return 0, None, None

        total_out = self._to_int(raw.get("nc"))

        rows = raw.get("data")
        if isinstance(rows, list):
            outage_events = len(rows)  # county rows count
        else:
            outage_events = None

        return total_out, None, outage_events

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        if not isinstance(raw, dict):
            return []

        rows = raw.get("data")
        if not isinstance(rows, list):
            return []

        out: List[Dict[str, Any]] = []
        fetched_at = datetime.now(timezone.utc).isoformat()

        for row in rows:
            if not isinstance(row, dict):
                continue

            county = (row.get("nm") or "Unknown").strip()
            customers_out = self._to_int(row.get("nc"))
            customers_served = self._to_int(row.get("tc"))

            out.append(
                {
                    "state": "PA",
                    "area_name": county,
                    "county_name": county,
                    "customers_out": customers_out,
                    "customers_served": customers_served,
                    "outage_events": None,  # muni breakdown exists but no explicit event count per county
                    "etr": None,
                    "start_time": None,
                    "percent_customers_out": self._to_percent(row.get("po")),
                    "source_type": "vendor_json",
                    "raw": {
                        **row,
                        "_meta": {
                            "generated_dt": raw.get("dt"),
                            "fetched_at": fetched_at,
                        },
                    },
                }
            )

        return out  # Helpers now inherited from BaseOutageClient

    @staticmethod
    def _to_percent(v: Any) -> Optional[float]:
        """
        'po' comes as '<1%' or '0.05%' etc.
        We'll parse to float percent (0.05) if possible.
        For '<1%' we return 1.0 as a conservative upper bound.
        """
        if v is None:
            return None
        if not isinstance(v, str):
            return None
        s = v.strip()
        if not s:
            return None
        if s.startswith("<") and s.endswith("%"):
            # "<1%" -> 1.0
            try:
                return float(s[1:-1])
            except Exception:
                return None
        if s.endswith("%"):
            try:
                return float(s[:-1])
            except Exception:
                return None
        try:
            return float(s)
        except Exception:
            return None
