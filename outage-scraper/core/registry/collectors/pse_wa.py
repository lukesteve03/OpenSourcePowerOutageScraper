# core/collectors/pse_wa.py

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


class PSEOutageClient(BaseOutageClient):
    """
    Puget Sound Energy outage map client.

    Source:
      GET https://www.pse.com/api/sitecore/OutageMap/AnonymoussMapListView

    Notes:
      - PseMap contains both planned and unplanned outages (see PointOfInterest.PlannedOutage / FilterType).
      - Customers served is NOT provided by this endpoint. Use your override file if you want served stability.
    """

    URL = "https://www.pse.com/api/sitecore/OutageMap/AnonymoussMapListView"

    def __init__(self) -> None:
        super().__init__(utility="Puget Sound Energy", region="WA")

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update(
            {
                "Accept": "application/json, text/plain, */*",
                "User-Agent": "PowerOutageScraper/1.0 (+https://github.com/yourrepo)",
                "Referer": "https://www.pse.com/outage/outage-map",
            }
        )
        return s

    # -----------------------------
    # Fetch
    # -----------------------------
    def fetch_raw(self) -> Any:
        resp = self.session.get(self.URL, timeout=30)
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _find_attr(attrs: List[Dict[str, Any]], ref: str) -> Optional[str]:
        """
        Attributes look like: {"Name":"Customers impacted","RefName":"Customers impacted","Value":"30",...}
        We match on RefName case-insensitively.
        """
        ref_l = ref.strip().lower()
        for a in attrs or []:
            if not isinstance(a, dict):
                continue
            rn = str(a.get("RefName") or a.get("Name") or "").strip().lower()
            if rn == ref_l:
                v = a.get("Value")
                return None if v is None else str(v)
        return None

    @staticmethod
    def _maybe_iso_from_mmdd_hhmm(s: Optional[str]) -> Optional[str]:
        """
        PSE sends strings like "02/11 09:20 AM" (no year, local time).
        We *do not* guess timezone/year here — keep raw string.
        If you later want, you can normalize with a WA-local tz + current year.
        """
        if not s:
            return None
        ss = str(s).strip()
        return ss if ss else None

    # -----------------------------
    # Normalization
    # -----------------------------
    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        if not isinstance(raw, dict):
            return 0, None, None

        # Totals: sum planned + unplanned customers affected
        unplanned = raw.get("UnplannedOutageSummary") or {}
        planned = raw.get("PlannedOutageSummary") or {}

        total_out = self._to_int(unplanned.get("CustomerAfftectedCount")) + self._to_int(
            planned.get("CustomerAfftectedCount")
        )

        # Served not provided
        total_served = None

        # Outage count: sum planned + unplanned counts if present
        outage_events = self._to_int(unplanned.get("OutageCount")) + self._to_int(planned.get("OutageCount"))
        outage_events = outage_events if outage_events > 0 else None

        return total_out, total_served, outage_events

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        if not isinstance(raw, dict):
            return []

        out: List[Dict[str, Any]] = []
        rows = raw.get("PseMap")
        if not isinstance(rows, list):
            return out

        for r in rows:
            if not isinstance(r, dict):
                continue

            dp = r.get("DataProvider") or {}
            poi = (dp.get("PointOfInterest") or {}) if isinstance(dp, dict) else {}
            attrs = (dp.get("Attributes") or []) if isinstance(dp, dict) else []

            # key fields
            outage_id = str(poi.get("Id") or self._find_attr(attrs, "OutageEventId") or "").strip() or None
            title = str(poi.get("Title") or "").strip() or "Unknown"

            customers_impacted_s = self._find_attr(attrs, "Customers impacted")
            customers_out = self._to_int(customers_impacted_s)

            status = self._find_attr(attrs, "Status")
            cause = self._find_attr(attrs, "Cause")
            start_time = self._maybe_iso_from_mmdd_hhmm(self._find_attr(attrs, "StartDate") or self._find_attr(attrs, "Start time"))
            etr = self._maybe_iso_from_mmdd_hhmm(
                self._find_attr(attrs, "Est. Restoration time") or self._find_attr(attrs, "Est.\nRestoration time")
            )

            planned = bool(poi.get("PlannedOutage")) if isinstance(poi.get("PlannedOutage"), bool) else None
            filter_type = str(poi.get("FilterType") or "").strip() or None

            # Polygon/BoundingBox can be useful later; keep in raw
            area_record: Dict[str, Any] = {
                "state": "WA",
                "area_name": title,            # city/area label shown on map
                "county_name": None,           # not provided here
                "customers_out": customers_out,
                "customers_served": None,      # not provided
                "outage_events": 1 if outage_id else None,
                "etr": etr,
                "start_time": start_time,
                "percent_customers_out": None,
                "source_type": "pse_sitecore_outages",
                "raw": {
                    "outage_id": outage_id,
                    "status": status,
                    "cause": cause,
                    "planned": planned,
                    "filter_type": filter_type,
                    "point": poi,
                    "data_provider": dp,
                    "polygon": r.get("Polygon"),
                    "bounding_box": r.get("BoundingBox"),
                },
            }

            out.append(area_record)

        return out
