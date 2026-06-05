from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


class SouthernCaliforniaEdisonClient(BaseOutageClient):
    """
    Southern California Edison (SCE) outage client
    Backed by ArcGIS FeatureServer.
    Produces COUNTY-level aggregates via groupByFieldsForStatistics.
    """

    LAYER_URL = (
        "https://services5.arcgis.com/z6hI6KRjKHvhNO0r/"
        "arcgis/rest/services/Outages_P_VwLayer/FeatureServer/0"
    )
    QUERY_URL = LAYER_URL + "/query"

    # common county-ish field names across ESRI layers
    COUNTY_FIELD_CANDIDATES = [
        "County",
        "CountyName",
        "COUNTY",
        "COUNTY_NAME",
        "County_Name",
        "CountyNm",
        "COUNTY_NM",
        "cnty",
        "cnty_name",
    ]

    def __init__(self) -> None:
        super().__init__(utility="Southern California Edison", region="CA")
        self._county_field: Optional[str] = None

    # ---------------------------------------------------------
    # Fetch raw
    # ---------------------------------------------------------

    def fetch_raw(self) -> Any:
        county_field = self._resolve_county_field()

        params = {
            "f": "json",
            "where": "JobStatus <> 'Z'",
            "returnGeometry": "false",
            "spatialRel": "esriSpatialRelIntersects",

            # group by county
            "groupByFieldsForStatistics": county_field,

            # compute totals per county
            "outStatistics": (
                '[{"onStatisticField":"OBJECTID",'
                '"outStatisticFieldName":"OutageEvents",'
                '"statisticType":"count"},'
                '{"onStatisticField":"NoOfAffectedCust_Inci",'
                '"outStatisticFieldName":"CustomersOut",'
                '"statisticType":"sum"}]'
            ),

            # include the county field in output feature attributes
            "outFields": county_field,
        }

        resp = self.session.get(self.QUERY_URL, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        if "error" in data:
            raise RuntimeError(f"SCE API error: {data['error']}")

        return {"county_field": county_field, "county_stats": data}

    # ---------------------------------------------------------
    # Totals
    # ---------------------------------------------------------

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        feats = raw["county_stats"].get("features", [])
        total_out = 0
        total_events = 0

        for f in feats:
            a = f.get("attributes", {})
            total_out += int(a.get("CustomersOut") or 0)
            total_events += int(a.get("OutageEvents") or 0)

        return int(total_out), None, int(total_events)

    # ---------------------------------------------------------
    # Normalize (county rows)
    # ---------------------------------------------------------

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        county_field = raw["county_field"]
        feats = raw["county_stats"].get("features", [])

        records: List[Dict[str, Any]] = []

        for f in feats:
            a = f.get("attributes", {})

            county = a.get(county_field) or "Unknown"
            customers_out = int(a.get("CustomersOut") or 0)
            events = int(a.get("OutageEvents") or 0)

            records.append(
                {
                    "state": "CA",
                    "area_name": str(county),     # county as the area bucket
                    "county_name": str(county),

                    "customers_out": customers_out,
                    "customers_served": None,
                    "outage_events": events,

                    "etr": None,                  # aggregated; per-county ETR not meaningful here
                    "start_time": None,           # same
                    "percent_customers_out": None,

                    "source_type": "esri_county_stats",
                    "raw": a,
                }
            )

        return records

    # ---------------------------------------------------------
    # Helpers
    # ---------------------------------------------------------

    def _resolve_county_field(self) -> str:
        """
        Fetch layer metadata (pjson) and pick a county field.
        Caches result after first call.
        """
        if self._county_field:
            return self._county_field

        meta = self._fetch_layer_metadata()
        fields = [f.get("name") for f in meta.get("fields", []) if f.get("name")]

        # exact candidate match first
        for cand in self.COUNTY_FIELD_CANDIDATES:
            if cand in fields:
                self._county_field = cand
                return cand

        # fallback: any field that contains 'county' (case-insensitive)
        for name in fields:
            if "county" in name.lower():
                self._county_field = name
                return name

        raise RuntimeError(
            "Could not find a county field in SCE layer metadata. "
            "Open the layer metadata (…/FeatureServer/0?f=pjson) and look for a county-like field."
        )

    def _fetch_layer_metadata(self) -> Dict[str, Any]:
        resp = self.session.get(self.LAYER_URL, params={"f": "pjson"}, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise RuntimeError(f"SCE layer metadata error: {data['error']}")
        return data
