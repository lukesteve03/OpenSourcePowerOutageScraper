# collectors/centerpoint.py
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from core.registry.base_collectors.client_base import BaseOutageClient


class CenterPointEnergyClient(BaseOutageClient):
    """
    CenterPoint (DataCapable) event list.

    Supports multiple regions (e.g., TX, IN) via param.
    """

    _REGION_TO_PATH = {
        "TX": "texas",
        "IN": "indiana",
    }

    BASE = "https://centerpoint.datacapable.com/"

    def __init__(self, region: str = "TX", *, base_url: str = BASE) -> None:
        region = (region or "").upper().strip()
        if region not in self._REGION_TO_PATH:
            raise ValueError(f"Unsupported CenterPoint region '{region}'. Supported: {sorted(self._REGION_TO_PATH)}")

        super().__init__(utility="CenterPoint Energy", region=region)

        region_path = self._REGION_TO_PATH[region]
        self.base_url = base_url.rstrip("/") + "/"

        # main events feed
        self.events_url = (
            f"{self.base_url}datacapable/v2/p/centerpoint/r/{region_path}/map/events/"
        )

        # optional counts endpoint (you linked this for IN; works for either region path)
        self.counts_url = (
            f"{self.base_url}datacapable/v2/p/centerpoint/r/{region_path}/map/events/count"
            f"?types=ZIP,CITY,COUNTY"
        )

    # ----------------------------
    # Fetch
    # ----------------------------

    def fetch_raw(self) -> Any:
        r = self.session.get(self.events_url, timeout=30)
        r.raise_for_status()
        return r.json()

    # Optional: if you ever want to pull the counts endpoint too
    def fetch_counts_raw(self) -> Any:
        r = self.session.get(self.counts_url, timeout=30)
        r.raise_for_status()
        return r.json()

    # ----------------------------
    # Totals
    # ----------------------------

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        if not isinstance(raw, list):
            return 0, None, None

        total_out = 0
        outage_events = 0

        for ev in raw:
            if not isinstance(ev, dict):
                continue
            out_i = self._to_int(ev.get("numPeople"))
            total_out += out_i
            if out_i > 0:
                outage_events += 1

        # Served isn't present in this event feed
        return total_out, None, outage_events

    # ----------------------------
    # Normalize
    # ----------------------------

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        if not isinstance(raw, list):
            return []

        out: List[Dict[str, Any]] = []
        fetched_at = datetime.now(timezone.utc).isoformat()

        for ev in raw:
            if not isinstance(ev, dict):
                continue

            props = self._props_map(ev.get("additionalProperties"))

            county = self._first(props.get("AREA_COUNTY")) or "Unknown"
            city = self._first(props.get("AREA_CITY"))
            zip_code = self._first(props.get("AREA_ZIP"))

            customers_out = self._to_int(ev.get("numPeople"))

            start_iso = self._ms_to_iso(ev.get("startTime"))
            etr_iso = self._ms_to_iso(ev.get("etrTime"))

            event_key = ev.get("identifier") or ev.get("id")

            out.append(
                {
                    "state": self.region,          # ✅ now TX or IN
                    "area_name": county,
                    "county_name": county,
                    "customers_out": customers_out,
                    "customers_served": None,
                    "outage_events": 1,
                    "etr": etr_iso,
                    "start_time": start_iso,
                    "percent_customers_out": None,
                    "source_type": "vendor_events",
                    "raw": {
                        **ev,
                        "_parsed": {
                            "event_key": event_key,
                            "county": county,
                            "city": city,
                            "zip": zip_code,
                        },
                    },
                    "fetched_at": fetched_at,
                }
            )

        return out  # Helpers now inherited from BaseOutageClient

    @staticmethod
    def _props_map(additional: Any) -> Dict[str, List[Any]]:
        m: Dict[str, List[Any]] = {}
        if not isinstance(additional, list):
            return m

        for item in additional:
            if not isinstance(item, dict):
                continue
            k = item.get("property")
            v = item.get("value")
            if not k:
                continue
            if isinstance(v, list):
                m[str(k)] = v
            elif v is None:
                m[str(k)] = []
            else:
                m[str(k)] = [v]
        return m

    @staticmethod
    def _first(v: Any) -> Optional[str]:
        if isinstance(v, list) and v:
            return str(v[0])
        if isinstance(v, str):
            return v
        return None
