# base_collectors/datacapable_county_base.py
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from core.registry.base_collectors.esri_base import BaseEsriClient
from core.registry.base_collectors.client_base import BaseOutageClient
import requests


@dataclass(frozen=True)
class DataCapableFieldMap:
    county: str = "county"
    customers_out: str = "customersAffected"
    customers_served: str = "customersServed"
    updated_ms: str = "lastUpdatedTime"
    latitude: str = "latitude"
    longitude: str = "longitude"
    percent_with_power: str = "percentageWithPower"


class BaseDataCapableCountyClient(BaseOutageClient):
    """
    DataCapable JSON endpoint client.
    Endpoint returns a LIST of county objects (not an ESRI feature set).
    """

    def __init__(
        self,
        *,
        utility_name: str,
        region: str,                 # e.g. "AR"
        service_url: str,            # full URL to /county endpoint
        field_map: Optional[Dict[str, str]] = None,
        timeout_s: int = 15,
        events_esri: Optional[Dict[str, Any]] = None,
        verify_ssl: bool = True,
    ) -> None:
        self.verify_ssl = verify_ssl
        super().__init__(utility=utility_name, region=region)

        self.utility_name = utility_name
        self.service_url = service_url.rstrip("/")
        fm = field_map or {}
        self.field_map = DataCapableFieldMap(
            county=fm.get("county", "county"),
            customers_out=fm.get("customers_out", "customersAffected"),
            customers_served=fm.get("customers_served", "customersServed"),
            updated_ms=fm.get("updated_ms", "lastUpdatedTime"),
            latitude=fm.get("latitude", "latitude"),
            longitude=fm.get("longitude", "longitude"),
            percent_with_power=fm.get("percent_with_power", "percentageWithPower"),
        )
        self.timeout_s = int(timeout_s)
        self.events_esri = events_esri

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

    def _fetch_outage_events_from_esri(self) -> Optional[int]:
        """
        Optional: fetch outage_events from an ESRI layer and compute:
          - distinct count via event_key if provided
          - else record count
        """
        cfg = self.events_esri
        if not isinstance(cfg, dict):
            return None

        try:
            service_url = cfg["service_url"]
            layer_id = int(cfg["layer_id"])
        except Exception:
            return None

        where = cfg.get("where", "1=1")
        out_fields = cfg.get("out_fields", "*")
        event_key = cfg.get("event_key")  # may be None

        # If event_key is provided, we only need that field to count distinct IDs.
        # Otherwise we can keep "*" or reduce to OBJECTID; keeping out_fields is fine.
        fm = {"event_key": event_key} if event_key else {"event_key": None}

        client = BaseEsriClient(
            service_url=service_url,
            layer_id=layer_id,
            utility_name=self.utility,
            region=self.region,
            where=where,
            out_fields=out_fields,
            return_geometry=False,
            field_map=fm,
            timeout_s=self.timeout_s,
        )

        payload = client.fetch_formatted()
        if not isinstance(payload, dict) or "error" in payload:
            return None

        # BaseEsriClient sets outage_events to distinct events if possible
        # (or record count if no event_key) in its format_raw()
        return payload.get("outage_events")

    @staticmethod
    def _clean_county(raw: Any) -> Optional[str]:
        """Override - uses underscore/space handling not in base clean_name."""
        if raw is None:
            return None
        s = str(raw).strip()
        if not s:
            return None
        s = s.replace("_", " ")
        s = s.replace("  ", " ")
        return s.title()

    def fetch_raw(self) -> Dict[str, Any]:
        resp = self.session.get(self.service_url, timeout=self.timeout_s)
        if not resp.ok:
            raise RuntimeError(
                f"DataCapable fetch failed: {resp.status_code} {resp.reason} body={resp.text[:300]!r}"
            )

        js = resp.json()
        if not isinstance(js, list):
            raise RuntimeError(f"Expected list JSON from DataCapable, got {type(js)}")

        return {
            "source_type": "datacapable_county",
            "service_url": self.service_url,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "rows": js,
        }

    def _normalize_row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        county = self._clean_county(row.get(self.field_map.county))

        customers_out = self._to_int(row.get(self.field_map.customers_out)) or 0
        customers_served = self._to_int(row.get(self.field_map.customers_served))

        updated_iso = self._ms_to_iso(row.get(self.field_map.updated_ms))
        lat = row.get(self.field_map.latitude)
        lng = row.get(self.field_map.longitude)

        # DataCapable gives percentage WITH power; convert to percent out if you want
        pct_with_power = row.get(self.field_map.percent_with_power)
        percent_out = None
        try:
            if pct_with_power is not None:
                percent_out = max(0.0, 100.0 - float(pct_with_power))
        except Exception:
            percent_out = None

        return {
            "state": self.region,                 # force real state code (AR/LA/MS/TX)
            "area_name": county or "area",
            "county_name": county,

            "customers_out": customers_out,
            "customers_served": customers_served,
            "outage_events": None,                # not provided by this endpoint

            "etr": None,                          # not provided here
            "start_time": updated_iso,            # best available time signal from this endpoint
            "percent_customers_out": percent_out,

            "source_type": "datacapable_county",
            "geom": {"latitude": lat, "longitude": lng} if (lat is not None or lng is not None) else None,
            "raw": row,
            "event_key": None,
        }

    def format_raw(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        rows = raw.get("rows") or []
        records = [self._normalize_row(r) for r in rows if isinstance(r, dict)]

        total_out = sum(int(r.get("customers_out") or 0) for r in records)

        served_seen = any(r.get("customers_served") is not None for r in records)
        total_served = sum(int(r.get("customers_served") or 0) for r in records) if served_seen else None

        outage_events = self._fetch_outage_events_from_esri()  # <-- NEW

        return {
            "utility": self.utility,
            "region": self.region,
            "data": records,
            "total_customers_out": total_out,
            "total_customers_served": total_served,
            "outage_events": outage_events,  # <-- NEW
            "raw_snapshot": raw,
            "meta": {
                "source_type": "datacapable_county",
                "service_url": self.service_url,
                "row_count": len(rows),
                "fetched_at": raw.get("fetched_at"),
                "events_esri": self.events_esri is not None,  # handy flag
            },
        }

    def fetch_formatted(self) -> Dict[str, Any]:
        return self.format_raw(self.fetch_raw())
