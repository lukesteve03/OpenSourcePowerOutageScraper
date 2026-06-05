# base_collectors/esri_base.py
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


@dataclass(frozen=True)
class EsriFieldMap:
    """
    Maps canonical names -> ESRI attributes keys.

    Everything optional; missing keys degrade gracefully.
    """
    state: Optional[str] = None
    county: Optional[str] = None
    area_name: Optional[str] = None

    customers_out: Optional[str] = None
    customers_served: Optional[str] = None

    outage_events: Optional[str] = None  # if the layer provides it
    event_key: Optional[str] = None      # if you want distinct-event counting

    etr: Optional[str] = None            # epoch-ms or string
    start_time: Optional[str] = None     # epoch-ms or string
    percent_customers_out: Optional[str] = None


class BaseEsriClient(BaseOutageClient):
    """
    ArcGIS MapServer layer client with a strict split:

      - fetch_raw(): HTTP only, returns raw features snapshot
      - format_raw(raw): pure transform to your canonical schema
      - fetch_formatted(): convenience wrapper
    """

    def __init__(
        self,
        *,
        service_url: str,
        layer_id: int,
        utility_name: str,
        region: str,
        where: str = "1=1",
        out_fields: str = "*",
        return_geometry: bool = False,
        field_map: Optional[Dict[str, str]] = None,
        timeout_s: int = 15,
        page_size: int = 2000,
        verify_ssl: bool = True,
    ) -> None:
        self.verify_ssl = verify_ssl
        super().__init__(utility=utility_name, region=region)

        service_url = service_url.rstrip("/")

        if not (service_url.endswith("/MapServer") or service_url.endswith("/FeatureServer")):
            raise ValueError("service_url must end with '/MapServer' or '/FeatureServer'")

        self.service_url = service_url

        # Keep naming convention used elsewhere (also set by super but we use utility_name)
        self.utility_name = utility_name

        self.layer_id = int(layer_id)

        self.where = where
        self.out_fields = out_fields
        self.return_geometry = bool(return_geometry)

        fm = field_map or {}
        self.field_map = EsriFieldMap(
            state=fm.get("state"),
            county=fm.get("county"),
            area_name=fm.get("area_name"),
            customers_out=fm.get("customers_out"),
            customers_served=fm.get("customers_served"),
            outage_events=fm.get("outage_events"),
            event_key=fm.get("event_key"),
            etr=fm.get("etr"),
            start_time=fm.get("start_time"),
            percent_customers_out=fm.get("percent_customers_out"),
        )

        self.timeout_s = int(timeout_s)
        self.page_size = int(page_size)

    # -----------------------------
    # HTTP/session
    # -----------------------------

    def _build_session(self) -> requests.Session:
        return self._browser_session(verify_ssl=self.verify_ssl)

    def _query_url(self) -> str:
        return f"{self.service_url}/{self.layer_id}/query"

    # -----------------------------
    # Public API: RAW
    # -----------------------------

    def fetch_raw(self) -> Dict[str, Any]:
        """
        Fetch ALL features from the layer (handles exceededTransferLimit pagination).
        Returns a raw snapshot dict you can store as-is.
        """
        features: List[Dict[str, Any]] = []
        offset = 0

        while True:
            params = {
                "f": "json",
                "where": self.where,
                "outFields": self.out_fields,
                "returnGeometry": "true" if self.return_geometry else "false",
                "resultOffset": offset,
                "resultRecordCount": self.page_size,
            }

            resp = self.session.get(self._query_url(), params=params, timeout=self.timeout_s)
            if not resp.ok:
                raise RuntimeError(
                    f"ESRI query failed: {resp.status_code} {resp.reason} "
                    f"body={resp.text[:300]!r}"
                )

            js = resp.json()
            if isinstance(js, dict) and "error" in js:
                raise RuntimeError(f"ESRI error: {js['error']}")

            chunk = js.get("features") or []
            if not isinstance(chunk, list):
                raise RuntimeError("ESRI response missing 'features' list")

            features.extend(chunk)

            if not bool(js.get("exceededTransferLimit")):
                break
            if not chunk:
                break

            offset += len(chunk)

        return {
            "source_type": "esri_layer",
            "service_url": self.service_url,
            "layer_id": self.layer_id,
            "query": {
                "where": self.where,
                "outFields": self.out_fields,
                "return_geometry": self.return_geometry,
                "page_size": self.page_size,
            },
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "features": features,
        }

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        """Override in your client or use format_raw()."""
        return (0, None, None)

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        """Override in your client or use format_raw()."""
        return []

    # -----------------------------
    # Formatting helpers
    # -----------------------------

    @staticmethod
    def _get_attr(attrs: Dict[str, Any], key: Optional[str]) -> Any:
        return attrs.get(key) if key else None

    @staticmethod
    def _clean_county(raw: Any) -> Optional[str]:
        """Override - uses dash split logic not in base clean_name."""
        if raw is None:
            return None
        s = str(raw).strip()
        if not s:
            return None
        base = s.split("-", 1)[0].strip()
        return base.title() if base else None

    def _normalize_feature(self, feature: Dict[str, Any]) -> Dict[str, Any]:
        attrs = feature.get("attributes") or {}
        geom = feature.get("geometry") if self.return_geometry else None

        state = self._get_attr(attrs, self.field_map.state) or (self.region if isinstance(self.region, str) and len(self.region) == 2 else None)

        county = self._clean_county(self._get_attr(attrs, self.field_map.county))

        area_name = self._get_attr(attrs, self.field_map.area_name) or county or "area"

        customers_out = self._to_int(self._get_attr(attrs, self.field_map.customers_out)) or 0
        customers_served = self._to_int(self._get_attr(attrs, self.field_map.customers_served))
        outage_events = self._to_int(self._get_attr(attrs, self.field_map.outage_events))

        percent_out = self._get_attr(attrs, self.field_map.percent_customers_out)

        etr_raw = self._get_attr(attrs, self.field_map.etr)
        start_raw = self._get_attr(attrs, self.field_map.start_time)

        etr_iso = self._ms_to_iso(etr_raw) if etr_raw is not None else None
        start_iso = self._ms_to_iso(start_raw) if start_raw is not None else None

        etr = etr_iso if etr_iso is not None else etr_raw
        start_time = start_iso if start_iso is not None else start_raw

        event_key = self._get_attr(attrs, self.field_map.event_key)

        return {
            "state": state,
            "area_name": area_name,
            "county_name": county,

            "customers_out": customers_out,
            "customers_served": customers_served,
            "outage_events": outage_events,

            "etr": etr,
            "start_time": start_time,
            "percent_customers_out": percent_out,

            "source_type": "esri_layer",
            "geom": geom,
            "raw": attrs,
            "event_key": event_key,
        }

    @staticmethod
    def _distinct_events(records: List[Dict[str, Any]]) -> int:
        keys = [
            r.get("event_key")
            for r in records
            if r.get("event_key") not in (None, "", "null")
        ]
        if keys:
            return len(set(keys))
        return len(records) if records else 0

    @staticmethod
    def _totals_from_records(records: List[Dict[str, Any]]) -> Tuple[int, Optional[int], Optional[int]]:
        total_out = 0

        served_sum = 0
        served_seen = False

        events_sum = 0
        events_seen = False

        for r in records:
            total_out += int(r.get("customers_out") or 0)

            cs = r.get("customers_served")
            if cs is not None:
                served_seen = True
                served_sum += int(cs)

            ev = r.get("outage_events")
            if ev is not None:
                events_seen = True
                events_sum += int(ev)

        total_served = served_sum if served_seen else None
        outage_events = events_sum if events_seen else None
        return total_out, total_served, outage_events

    # -----------------------------
    # Public API: FORMATTED
    # -----------------------------

    def format_raw(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        raw_features = raw.get("features") or []
        records = [self._normalize_feature(f) for f in raw_features]

        total_out, total_served, events_sum = self._totals_from_records(records)
        outage_events = events_sum if events_sum is not None else self._distinct_events(records)

        return {
            "utility": self.utility,
            "region": self.region,
            "data": records,
            "total_customers_out": total_out,
            "total_customers_served": total_served,
            "outage_events": outage_events,
            "raw_snapshot": raw,
            "meta": {
                "source_type": "esri_layer",
                "service_url": self.service_url,
                "layer_id": self.layer_id,
                "feature_count": len(raw_features),
                "where": self.where,
                "out_fields": self.out_fields,
                "return_geometry": self.return_geometry,
                "fetched_at": raw.get("fetched_at"),
            },
        }

    def fetch_formatted(self) -> Dict[str, Any]:
        return self.format_raw(self.fetch_raw())
