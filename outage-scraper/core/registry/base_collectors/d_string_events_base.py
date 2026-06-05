from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


def _get_path(obj: Any, path: str) -> Any:
    """
    Minimal dotted-path getter.
    Supports:
      - "FIELD" for dict key
      - nested: "a.b.c"
    """
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


class DStringEventsClient(BaseOutageClient):
    """
    Generic backend for feeds that return:
      { "d": "<json string>" }
    where "d" is JSON text representing a list[dict].

    Normalization is driven by a field_map that maps canonical fields to provider keys.

    Required field_map keys:
      - customers_out

    Optional field_map keys:
      - area_name
      - county_name
      - etr
      - start_time
      - event_key
      - lon
      - lat
      - status       (used for filtering if configured)
    """

    def __init__(
        self,
        utility: str,
        region: str,
        data_url: str,
        field_map: Dict[str, str],
        *,
        source_type: str = "d_string_events",
        state: Optional[str] = None,
        # Optional filtering:
        status_exclude: Optional[List[str]] = None,
        # If the feed has a boolean-ish planned flag etc., you can add more later
    ) -> None:
        super().__init__(utility=utility, region=region)
        self.data_url = data_url
        self.field_map = field_map
        self.source_type = source_type
        self.state = state
        self.status_exclude = [s.upper() for s in (status_exclude or [])]

        if "customers_out" not in self.field_map:
            raise ValueError("field_map must include 'customers_out'")

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update(
            {
                "Accept": "application/json, text/plain, */*",
                "User-Agent": "PowerOutageScraper/1.0",
            }
        )
        return s

    def fetch_raw(self) -> Any:
        resp = self.session.get(self.data_url, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def _parse_rows(self, raw: Any) -> List[Dict[str, Any]]:
        if not isinstance(raw, dict):
            return []

        d = raw.get("d")

        # Sometimes it's already a list
        if isinstance(d, list):
            return [r for r in d if isinstance(r, dict)]

        if not isinstance(d, str) or not d.strip():
            return []

        try:
            parsed = json.loads(d)
        except json.JSONDecodeError:
            return []

        if isinstance(parsed, list):
            return [r for r in parsed if isinstance(r, dict)]
        return []

    def _row_is_excluded(self, row: Dict[str, Any]) -> bool:
        status_key = self.field_map.get("status")
        if not status_key or not self.status_exclude:
            return False

        status_val = _get_path(row, status_key)
        if status_val is None:
            return False

        status_norm = str(status_val).strip().upper()
        return status_norm in self.status_exclude

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        rows = self._parse_rows(raw)

        total_out = 0
        events = 0
        cust_key = self.field_map["customers_out"]

        for r in rows:
            if self._row_is_excluded(r):
                continue
            total_out += int(_get_path(r, cust_key) or 0)
            events += 1

        return total_out, None, events

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        rows = self._parse_rows(raw)
        out: List[Dict[str, Any]] = []

        cust_key = self.field_map["customers_out"]

        area_key = self.field_map.get("area_name")
        county_key = self.field_map.get("county_name")
        etr_key = self.field_map.get("etr")
        start_key = self.field_map.get("start_time")
        event_key = self.field_map.get("event_key")
        lon_key = self.field_map.get("lon")
        lat_key = self.field_map.get("lat")

        for r in rows:
            if self._row_is_excluded(r):
                continue

            customers_out = int(_get_path(r, cust_key) or 0)

            area_name = str(_get_path(r, area_key) or "Unknown").strip() if area_key else "Unknown"
            county_name = str(_get_path(r, county_key)).strip() if county_key and _get_path(r, county_key) is not None else None

            etr = _get_path(r, etr_key) if etr_key else None
            start_time = _get_path(r, start_key) if start_key else None

            ev_id = _get_path(r, event_key) if event_key else None

            lon = _get_path(r, lon_key) if lon_key else None
            lat = _get_path(r, lat_key) if lat_key else None

            out.append(
                {
                    "area_name": area_name,
                    "county_name": county_name,
                    "customers_out": customers_out,
                    "customers_served": None,
                    "outage_events": 1,
                    "etr": etr,
                    "start_time": start_time,
                    "percent_customers_out": None,
                    "source_type": self.source_type,
                    "raw": {
                        "event_key": ev_id,
                        "row": r,
                        "coords": {"lon": lon, "lat": lat},
                    },
                }
            )

        return out
