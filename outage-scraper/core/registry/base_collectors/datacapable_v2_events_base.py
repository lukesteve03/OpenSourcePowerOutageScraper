# core/base_collectors/datacapable_v2_events_base.py
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


@dataclass(frozen=True)
class DataCapableV2EventsFieldMap:
    # event identity
    id: str = "id"
    identifier: str = "identifier"

    # counts + timing
    customers_out: str = "numPeople"
    start_ms: str = "startTime"
    updated_ms: str = "lastUpdatedTime"
    etr_ms: str = "etrTime"

    # geometry
    latitude: str = "latitude"
    longitude: str = "longitude"

    # enrichment
    additional_properties: str = "additionalProperties"
    additional_property_key: str = "property"
    additional_property_value: str = "value"


class BaseDataCapableV2EventsClient(BaseOutageClient):
    """
    DataCapable v2 events endpoint.
    Example:
      https://utilisocial.io/daticapable/v2/p/NES/map/events/

    Payload: LIST of outage events like:
      {
        "id": 2025487,
        "startTime": 1770751868000,
        "lastUpdatedTime": 1770772213000,
        "etrTime": 1770787800000,
        "numPeople": 3,
        "identifier": "Job....",
        "latitude": 40.49,
        "longitude": -79.87,
        "additionalProperties": [
          {"property":"counties","value":["ALLEGHENY"]},
          {"property":"municipalities","value":["PITTSBURGH"]},
          {"property":"zips","value":["15238"]}
        ]
      }
    """

    def __init__(
        self,
        *,
        utility_name: str,
        region: str,
        service_url: Optional[str] = None,
        data_url: Optional[str] = None,  # allow legacy naming
        field_map: Optional[Dict[str, str]] = None,
        timeout_s: int = 15,
        verify_ssl: bool = True,
    ) -> None:
        self.verify_ssl = verify_ssl
        super().__init__(utility=utility_name, region=region)

        url = (service_url or data_url)
        if not url:
            raise ValueError("DataCapable v2 events requires 'service_url' (or legacy 'data_url').")

        self.utility_name = utility_name
        self.service_url = str(url).rstrip("/")
        fm = field_map or {}

        self.field_map = DataCapableV2EventsFieldMap(
            id=fm.get("id", "id"),
            identifier=fm.get("identifier", "identifier"),
            customers_out=fm.get("customers_out", "numPeople"),
            start_ms=fm.get("start_ms", "startTime"),
            updated_ms=fm.get("updated_ms", "lastUpdatedTime"),
            etr_ms=fm.get("etr_ms", "etrTime"),
            latitude=fm.get("latitude", "latitude"),
            longitude=fm.get("longitude", "longitude"),
            additional_properties=fm.get("additional_properties", "additionalProperties"),
            additional_property_key=fm.get("additional_property_key", "property"),
            additional_property_value=fm.get("additional_property_value", "value"),
        )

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

    # -----------------------------
    # helpers - using inherited from BaseOutageClient
    # -----------------------------

    def _extract_additional_lists(self, row: Dict[str, Any]) -> Tuple[List[str], List[str], List[str]]:
        """
        Pull lists from additionalProperties:
          - counties: ["ALLEGHENY"]
          - municipalities: ["PITTSBURGH"]
          - zips: ["15238"]
        """
        props = row.get(self.field_map.additional_properties)
        if not isinstance(props, list):
            return ([], [], [])

        counties: List[str] = []
        municipalities: List[str] = []
        zips: List[str] = []

        for item in props:
            if not isinstance(item, dict):
                continue
            k = item.get(self.field_map.additional_property_key)
            v = item.get(self.field_map.additional_property_value)

            if not isinstance(k, str):
                continue
            key = k.strip().lower()

            if key == "counties":
                if isinstance(v, list):
                    counties = [self._clean_name(x) for x in v if self._clean_name(x)]
                elif isinstance(v, str):
                    c = self._clean_name(v)
                    counties = [c] if c else []
            elif key == "municipalities":
                if isinstance(v, list):
                    municipalities = [self._clean_name(x) for x in v if self._clean_name(x)]
                elif isinstance(v, str):
                    m = self._clean_name(v)
                    municipalities = [m] if m else []
            elif key == "zips":
                if isinstance(v, list):
                    zips = [str(x).strip() for x in v if str(x).strip()]
                elif isinstance(v, str):
                    s = v.strip()
                    zips = [s] if s else []

        return (counties, municipalities, zips)

    # -----------------------------
    # fetch / normalize
    # -----------------------------
    def fetch_raw(self) -> Dict[str, Any]:
        resp = self.session.get(self.service_url, timeout=self.timeout_s)
        if not resp.ok:
            raise RuntimeError(
                f"DataCapable v2 events fetch failed: {resp.status_code} {resp.reason} body={resp.text[:300]!r}"
            )

        js = resp.json()
        if not isinstance(js, list):
            raise RuntimeError(f"Expected list JSON from DataCapable v2 events, got {type(js)}")

        return {
            "source_type": "datacapable_v2_events",
            "service_url": self.service_url,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "rows": js,
        }

    def _normalize_row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        customers_out = self._to_int(row.get(self.field_map.customers_out)) or 0

        start_iso = self._ms_to_iso(row.get(self.field_map.start_ms))
        updated_iso = self._ms_to_iso(row.get(self.field_map.updated_ms))
        etr_iso = self._ms_to_iso(row.get(self.field_map.etr_ms))

        lat = row.get(self.field_map.latitude)
        lng = row.get(self.field_map.longitude)

        event_key = row.get(self.field_map.identifier) or row.get(self.field_map.id)

        counties, municipalities, zips = self._extract_additional_lists(row)

        # best-effort "area_name": county > municipality > zip > "event"
        county_name = counties[0] if counties else None
        muni_name = municipalities[0] if municipalities else None
        zip_name = zips[0] if zips else None

        area_name = county_name or muni_name or zip_name or "event"

        return {
            "state": self.region,
            "area_name": area_name,
            "county_name": county_name,

            "customers_out": customers_out,
            "customers_served": None,
            "outage_events": 1,

            "etr": etr_iso,
            "start_time": start_iso or updated_iso,
            "percent_customers_out": None,

            "source_type": "datacapable_v2_events",
            "geom": {"latitude": lat, "longitude": lng} if (lat is not None or lng is not None) else None,
            "raw": row,
            "event_key": event_key,
        }

    def format_raw(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        rows = raw.get("rows") or []
        records = [self._normalize_row(r) for r in rows if isinstance(r, dict)]

        total_out = sum(int(r.get("customers_out") or 0) for r in records)

        keys = [r.get("event_key") for r in records if r.get("event_key") is not None]
        outage_events = len(set(keys)) if keys else len(records)

        return {
            "utility": self.utility,
            "region": self.region,
            "data": records,
            "total_customers_out": total_out,
            "total_customers_served": None,
            "outage_events": outage_events,
            "raw_snapshot": raw,
            "meta": {
                "source_type": "datacapable_v2_events",
                "service_url": self.service_url,
                "row_count": len(rows),
                "fetched_at": raw.get("fetched_at"),
            },
        }

    def fetch_formatted(self) -> Dict[str, Any]:
        return self.format_raw(self.fetch_raw())
