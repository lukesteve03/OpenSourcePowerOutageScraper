from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


class RiEnergyRIClient(BaseOutageClient):
    DATA_URL = "https://outagemap.rienergy.com/OMAP/api/Omap/Outage/Tabular?opco=RI"

    def __init__(self) -> None:
        super().__init__(utility="Rhode Island Energy", region="RI")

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

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        total_out = self._to_int((raw or {}).get("oc"))

        total_served = 0
        events = 0  # count mun entries with customers_out > 0

        for county in (raw or {}).get("data") or []:
            mun_list = (county or {}).get("mun") or []
            if isinstance(mun_list, list) and mun_list:
                for mun in mun_list:
                    cust_out = self._to_int((mun or {}).get("nc"))
                    cust_served = self._to_int((mun or {}).get("tc"))
                    total_served += cust_served
                    if cust_out > 0:
                        events += 1
            else:
                # fallback: county-only
                cust_out = self._to_int((county or {}).get("nc"))
                cust_served = self._to_int((county or {}).get("tc"))
                total_served += cust_served
                if cust_out > 0:
                    events += 1

        return total_out, (total_served or None), (events or None)

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []

        for county in (raw or {}).get("data") or []:
            county_name = (county or {}).get("nm")  # e.g. "Providence"

            # Municipality-level rows (preferred)
            mun_list = (county or {}).get("mun") or []
            if isinstance(mun_list, list) and mun_list:
                for mun in mun_list:
                    customers_out = self._to_int((mun or {}).get("nc"))
                    customers_served = self._to_int((mun or {}).get("tc"))

                    rows.append(
                        {
                            "state": "RI",
                            "area_name": str((mun or {}).get("nm") or "Unknown"),
                            "county_name": str(county_name) if county_name else None,
                            "customers_out": customers_out,
                            "customers_served": customers_served if customers_served > 0 else None,
                            "outage_events": 1,
                            "etr": None,
                            "start_time": None,
                            "percent_customers_out": None,  # they give "po" but it's string like "<1%"
                            "source_type": "ri_energy_omap_tabular_mun",
                            "raw": mun,
                        }
                    )
                continue

            # Fallback: county row only
            customers_out = self._to_int((county or {}).get("nc"))
            customers_served = self._to_int((county or {}).get("tc"))
            rows.append(
                {
                    "state": "RI",
                    "area_name": str(county_name or "Unknown"),
                    "county_name": str(county_name) if county_name else None,
                    "customers_out": customers_out,
                    "customers_served": customers_served if customers_served > 0 else None,
                    "outage_events": 1,
                    "etr": None,
                    "start_time": None,
                    "percent_customers_out": None,
                    "source_type": "ri_energy_omap_tabular_county",
                    "raw": county,
                }
            )

        return rows
