# base_collectors/cloud_coop_base.py
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


@dataclass(frozen=True)
class CloudCoopDatasetPrefs:
    """
    Dataset selection strategy.

    - preferred_ids: checked first (case-insensitive exact match)
    - preferred_descriptions: checked next (case-insensitive contains match)
    - fallback_most_regions: if nothing matches, pick dataset with max regions
    """
    preferred_ids: Tuple[str, ...] = ("Counties", "County", "COUNTIES", "COUNTY")
    preferred_descriptions: Tuple[str, ...] = ("county", "counties", "municip", "city", "zip")
    fallback_most_regions: bool = True

    # Optional hard override (if you *know* you want Zip or BD etc.)
    force_dataset_id: Optional[str] = None


class BaseCloudCoopClient(BaseOutageClient):
    """
    Generic client for outagemap-data.cloud.coop Hosted_Outage_Map summary.json

    Observed schema:
      {
        "totalServed": 40078,
        "outages": [ ... ],
        "regionDataSets": [
          { "id": "Zip", "description": "Zip Code", "regions": [...] },
          { "id": "Counties", "description": "County", "regions": [...] },
          ...
        ],
        "lastUpdate": 1769144393394,
        "configurationId": 1740084366762
      }
    """

    def __init__(
        self,
        summary_url: str,
        utility_name: str,
        region: str,
        *,
        dataset_prefs: CloudCoopDatasetPrefs = CloudCoopDatasetPrefs(),
        verify_ssl: bool = True,
    ) -> None:
        if not summary_url:
            raise ValueError("BaseCloudCoopClient requires summary_url")

        # Must set before super().__init__() — _build_session uses verify_ssl
        self.verify_ssl = verify_ssl
        self.summary_url = summary_url
        self.dataset_prefs = dataset_prefs

        super().__init__(utility=utility_name, region=region)

    # -------------------------------------------------
    # Session
    # -------------------------------------------------

    def _build_session(self) -> requests.Session:
        return self._browser_session(verify_ssl=self.verify_ssl)

    # -------------------------------------------------
    # ABC stubs (fetch_formatted is overridden below)
    # -------------------------------------------------

    def fetch_raw(self) -> Any:
        return self.fetch_summary_raw()

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        """Not used directly — fetch_formatted calls _extract_totals_from_summary."""
        return self._extract_totals_from_summary(raw)

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        """Not used directly — fetch_formatted calls _normalize_regions."""
        return self._normalize_regions(raw)

    # -------------------------------------------------
    # Fetch
    # -------------------------------------------------

    def fetch_summary_raw(self) -> Dict[str, Any]:
        resp = self.session.get(self.summary_url, timeout=20)
        if not resp.ok:
            raise RuntimeError(
                f"CloudCoop summary failed: {resp.status_code} {resp.reason} body={resp.text[:300]!r}"
            )
        js = resp.json()
        if not isinstance(js, dict):
            raise RuntimeError("CloudCoop summary payload is not a JSON object")
        return js

    # -------------------------------------------------
    # Totals
    # -------------------------------------------------

    def _extract_totals_from_summary(self, summary: Dict[str, Any]) -> Tuple[int, Optional[int], Optional[int]]:
        total_served = self._to_int_or_none(summary.get("totalServed"))

        outage_events: Optional[int] = None
        outages = summary.get("outages")
        if isinstance(outages, list):
            outage_events = len(outages)

        # Prefer summing across the selected region dataset
        total_out: int = 0
        regions = self._pick_regions_list(summary)
        if regions is not None:
            for r in regions:
                if not isinstance(r, dict):
                    continue
                total_out += self._to_int(r.get("numberOut"))
        else:
            # fallback proxy
            total_out = int(outage_events or 0)

        return total_out, total_served, outage_events

    # -------------------------------------------------
    # Dataset selection
    # -------------------------------------------------

    def _pick_dataset(self, summary: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        rds = summary.get("regionDataSets")
        if not isinstance(rds, list) or not rds:
            return None

        # Hard override (exact id match, case-insensitive)
        if self.dataset_prefs.force_dataset_id:
            want = self.dataset_prefs.force_dataset_id.strip().lower()
            for ds in rds:
                if isinstance(ds, dict) and str(ds.get("id", "")).strip().lower() == want:
                    return ds

        # 1) Prefer exact id matches (case-insensitive)
        preferred_ids = {p.strip().lower() for p in self.dataset_prefs.preferred_ids if p}
        for ds in rds:
            if not isinstance(ds, dict):
                continue
            ds_id = str(ds.get("id", "")).strip().lower()
            if ds_id in preferred_ids:
                return ds

        # 2) Prefer description contains matches (case-insensitive)
        preferred_desc = [p.strip().lower() for p in self.dataset_prefs.preferred_descriptions if p]
        for key in preferred_desc:
            for ds in rds:
                if not isinstance(ds, dict):
                    continue
                desc = str(ds.get("description", "")).strip().lower()
                if key and key in desc:
                    return ds

        # 3) If only one dataset, pick it
        if len(rds) == 1 and isinstance(rds[0], dict):
            return rds[0]

        # 4) Fallback: pick dataset with most regions
        if self.dataset_prefs.fallback_most_regions:
            best: Optional[Dict[str, Any]] = None
            best_n = -1
            for ds in rds:
                if not isinstance(ds, dict):
                    continue
                regions = ds.get("regions")
                n = len(regions) if isinstance(regions, list) else 0
                if n > best_n:
                    best_n = n
                    best = ds
            return best

        return None

    def _pick_regions_list(self, summary: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
        ds = self._pick_dataset(summary)
        if not ds:
            return None
        regions = ds.get("regions")
        return regions if isinstance(regions, list) else None

    # -------------------------------------------------
    # Normalize regions
    # -------------------------------------------------

    def _normalize_regions(self, summary: Dict[str, Any]) -> List[Dict[str, Any]]:
        regions = self._pick_regions_list(summary)
        if not regions:
            return []

        ds = self._pick_dataset(summary) or {}
        ds_id = ds.get("id")
        ds_desc = ds.get("description")

        out: List[Dict[str, Any]] = []
        default_state = self._infer_single_state()

        for r in regions:
            if not isinstance(r, dict):
                continue

            name = r.get("id") or r.get("name") or r.get("description")
            cust_out = self._to_int(r.get("numberOut"))
            cust_served = self._to_int_or_none(r.get("numberServed"))

            out.append({
                "state": default_state,
                "area_name": name,
                "county_name": name,
                "customers_out": cust_out,
                "customers_served": cust_served,
                "outage_events": None,
                "source_type": "cloud_coop_regions",
                "area_level": str(ds_desc or ds_id or "unknown"),
                "raw": r,
            })

        return out

    # -------------------------------------------------
    # Unified public API
    # -------------------------------------------------

    def fetch_formatted(self) -> Dict[str, Any]:
        summary = self.fetch_summary_raw()
        total_out, total_served, outage_events = self._extract_totals_from_summary(summary)

        regions_norm = self._normalize_regions(summary)
        data: Any = regions_norm if regions_norm else summary

        return {
            "utility": self.utility,
            "region": self.region,
            "data": data,
            "total_customers_out": total_out,
            "total_customers_served": total_served,
            "outage_events": outage_events,
        }