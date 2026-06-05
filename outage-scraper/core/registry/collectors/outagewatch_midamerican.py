# core/collectors/outagewatch_midamerican_client.py
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


class MidAmericanOutageWatchClient(BaseOutageClient):
    """
    MidAmerican Energy (OutageWatch) client.

    Uses:
      - CountyInfo (canonical): customers_out + customers_served by county
      - CityOutageData (enrichment): outage_events (Incidents) + optional city rows

    Mapping:
      - customers_out := NumOutages
      - customers_served := PremiseCount (county endpoint only)
      - outage_events := sum(Incidents) from city endpoint (if enabled)
    """

    COUNTY_URL = "https://www.midamericanenergy.com/OutageWatch/api/County/CountyInfo/"
    CITY_URL = "https://www.midamericanenergy.com/OutageWatch/api/City/CityOutageData/"

    def __init__(
        self,
        utility: str = "MidAmerican Energy Company",
        region: str = "IA_SD_IL",
        *,
        include_city_enrichment: bool = True,
        timeout_s: float = 20.0,
    ) -> None:
        super().__init__(utility=utility, region=region)
        self.include_city_enrichment = include_city_enrichment
        self.timeout_s = timeout_s

    # ---------- session / helpers ----------

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update(
            {
                "Content-Type": "application/json",
                "Accept": "application/json, text/plain, */*",
                "X-Requested-With": "XMLHttpRequest",
            }
        )
        return s

    @staticmethod
    def _parse_percent(s: Any) -> Optional[float]:
        """
        PercentOut examples:
          "< 1%"
          "   1.59%"
        Returns float percent in [0,100] or None if unknown.
        """
        if s is None:
            return None
        if not isinstance(s, str):
            return None
        txt = s.strip()
        if not txt:
            return None
        if txt.startswith("<"):
            # "< 1%" -> treat as 1.0 (upper bound-ish) or 0.99; pick 1.0
            txt = txt.replace("<", "").strip()
        if txt.endswith("%"):
            txt = txt[:-1].strip()
        try:
            return float(txt)
        except Exception:
            return None

    # ---------- required BaseOutageClient hooks ----------

    def fetch_raw(self) -> Any:
        """
        Return a dict with both raw responses so _extract_totals/_normalize_data can use them.
        """
        county = self.session.post(self.COUNTY_URL, json={}, timeout=self.timeout_s)
        county.raise_for_status()
        county_json = county.json()

        city_json = None
        if self.include_city_enrichment:
            city = self.session.post(self.CITY_URL, json={}, timeout=self.timeout_s)
            city.raise_for_status()
            city_json = city.json()

        return {"county": county_json, "city": city_json}

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        county_rows = (raw or {}).get("county")
        if not isinstance(county_rows, list):
            raise ValueError(f"Unexpected county JSON shape: {type(county_rows)}")

        total_out = 0
        total_served = 0

        for r in county_rows:
            if not isinstance(r, dict):
                continue
            total_out += self._to_int(r.get("NumOutages"))
            total_served += self._to_int(r.get("PremiseCount"))

        # Outage "events": sum of Incidents from city endpoint (if present)
        outage_events: Optional[int] = None
        city_rows = (raw or {}).get("city")
        if isinstance(city_rows, list):
            inc = 0
            for r in city_rows:
                if not isinstance(r, dict):
                    continue
                inc += self._to_int(r.get("Incidents"))
            outage_events = inc if inc > 0 else None

        return total_out, (total_served if total_served > 0 else None), outage_events

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        county_rows = (raw or {}).get("county")
        if not isinstance(county_rows, list):
            return []

        data: List[Dict[str, Any]] = []

        for r in county_rows:
            if not isinstance(r, dict):
                continue

            county = (r.get("CountyNam") or "").strip() or "Unknown"
            out_i = self._to_int(r.get("NumOutages"))
            served_i = self._to_int(r.get("PremiseCount"))
            pct = self._parse_percent(r.get("PercentOut"))

            data.append(
                {
                    "state": None,
                    "area_name": county,
                    "county_name": county,
                    "customers_out": out_i,
                    "customers_served": served_i if served_i > 0 else None,
                    "outage_events": None,  # city endpoint has incidents; keep county rows clean
                    "etr": None,
                    "start_time": None,
                    "percent_customers_out": pct,
                    "source_type": "outagewatch_county",
                    "raw": r,
                }
            )

        # Optional enrichment row(s) — appended as diagnostics, won't affect totals unless you choose to.
        city_rows = (raw or {}).get("city")
        if isinstance(city_rows, list) and city_rows:
            for r in city_rows:
                if not isinstance(r, dict):
                    continue
                area = (r.get("Area") or "").strip() or "Unknown"
                metro = (r.get("MetroArea") or "").strip() or None

                data.append(
                    {
                        "state": None,
                        "area_name": area,
                        "county_name": None,
                        "customers_out": self._to_int(r.get("NumOutages")),
                        "customers_served": None,  # not provided at city level
                        "outage_events": self._to_int(r.get("Incidents")) or None,
                        "etr": None,
                        "start_time": None,
                        "percent_customers_out": None,
                        "source_type": "outagewatch_city",
                        "raw": {"metro_area": metro, **r},
                    }
                )

        return data


# Convenience wrapper if your registry expects a callable fetcher()
def fetch_midamerican_outagewatch() -> Dict[str, Any]:
    return MidAmericanOutageWatchClient().fetch_formatted()
