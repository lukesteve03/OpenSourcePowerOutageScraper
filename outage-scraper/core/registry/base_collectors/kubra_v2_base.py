# collectors/kubra_v2_base.py
from __future__ import annotations

from typing import Any, Dict, Optional, List, Tuple
import requests

from core.registry.base_collectors.client_base import BaseOutageClient


class BaseKubraV2Client(BaseOutageClient):
    """
    Generic client for "legacy / embedded" KUBRA v2 outage maps that expose:

        /data/outageSummary.json?v=2
        /data/outages.json?v=2
        /data/boundaries.json?v=2   (optional, best for county-level)

    If boundaries_url is provided and returns county/area rows, we prefer it
    as `data` and recompute totals from it (most accurate).
    """

    def __init__(
        self,
        outages_summary_url: str,
        outages_url: str,
        utility_name: str,
        region: str,
        *,
        boundaries_url: Optional[str] = None,
        timeout_s: int = 15,
        verify_ssl: bool = True,
    ) -> None:
        if not outages_summary_url or not outages_url:
            raise ValueError("BaseKubraV2Client requires outages_summary_url and outages_url")

        # Must set before super().__init__() — _build_session uses verify_ssl
        self.verify_ssl = verify_ssl
        self.outages_summary_url = outages_summary_url
        self.outages_url = outages_url
        self.boundaries_url = boundaries_url
        self.timeout_s = int(timeout_s)

        super().__init__(utility=utility_name, region=region)
    

    # -------------------------------------------------
    # HTTP / session
    # -------------------------------------------------

    def _build_session(self) -> requests.Session:
        return self._browser_session(verify_ssl=self.verify_ssl)

    # -------------------------------------------------
    # ABC stubs — fetch_formatted() is overridden below
    # -------------------------------------------------

    def fetch_raw(self) -> Any:
        return self.fetch_summary_raw()

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        return []

    # -------------------------------------------------
    # Fetchers
    # -------------------------------------------------

    def fetch_summary_raw(self) -> Dict[str, Any]:
        resp = self.session.get(self.outages_summary_url, timeout=self.timeout_s)
        if not resp.ok:
            raise RuntimeError(
                f"KUBRA v2 outageSummary failed: {resp.status_code} {resp.reason} "
                f"url={self.outages_summary_url!r} body={resp.text[:300]!r}"
            )
        return resp.json()

    def fetch_outages_raw(self) -> Any:
        resp = self.session.get(self.outages_url, timeout=self.timeout_s)
        if not resp.ok:
            raise RuntimeError(
                f"KUBRA v2 outages failed: {resp.status_code} {resp.reason} "
                f"url={self.outages_url!r} body={resp.text[:300]!r}"
            )
        return resp.json()

    def fetch_boundaries_raw(self) -> Any:
        if not self.boundaries_url:
            raise RuntimeError("No boundaries_url configured for this KUBRA v2 client")

        resp = self.session.get(self.boundaries_url, timeout=self.timeout_s)
        if not resp.ok:
            raise RuntimeError(
                f"KUBRA v2 boundaries failed: {resp.status_code} {resp.reason} "
                f"url={self.boundaries_url!r} body={resp.text[:300]!r}"
            )
        return resp.json()

    # -------------------------------------------------
    # Helpers
    # -------------------------------------------------

    def _infer_state(self) -> Optional[str]:
        return self._infer_single_state()

    # -------------------------------------------------
    # Totals extraction
    # -------------------------------------------------

    def _extract_totals(self, summary: Any) -> Tuple[int, Optional[int], Optional[int]]:
        """
        Pull (total_customers_out, total_customers_served, outage_events)
        from a KUBRA v2-ish summary payload.
        """
        total_out: Optional[int] = None
        total_served: Optional[int] = None
        outage_events: Optional[int] = None

        if not isinstance(summary, dict):
            return 0, None, None

        # Schema B: customersOutNow/customersServed
        if "customersOutNow" in summary or "customersServed" in summary:
            total_out = (
                self._to_int(summary.get("customersOutNow"))
                or self._to_int(summary.get("customersOut"))
                or self._to_int(summary.get("customers_out"))
                or self._to_int(summary.get("customersAffected"))
            )
            total_served = (
                self._to_int(summary.get("customersServed"))
                or self._to_int(summary.get("customers_served"))
            )

            streets = summary.get("streetsAffected")
            if isinstance(streets, list):
                outage_events = len(streets)

            return (total_out or 0), total_served, outage_events

        # Schema A: nested summary
        s = summary.get("summary")
        if isinstance(s, dict):
            total_out = (
                self._to_int(s.get("customersOut"))
                or self._to_int(s.get("customers_out"))
                or self._to_int(s.get("cust_a"))
                or self._to_int(s.get("totalCustAffected"))
                or self._to_int(s.get("total_customers_out"))
            )
            total_served = (
                self._to_int(s.get("customersServed"))
                or self._to_int(s.get("customers_served"))
                or self._to_int(s.get("cust_s"))
                or self._to_int(s.get("totalCustServed"))
                or self._to_int(s.get("total_customers_served"))
            )
            outage_events = (
                self._to_int(s.get("numOutages"))
                or self._to_int(s.get("outageCount"))
                or self._to_int(s.get("outage_events"))
                or self._to_int(s.get("total_outages"))
            )

        # Fallback: top-level variants
        if total_out is None:
            total_out = (
                self._to_int(summary.get("customersOut"))
                or self._to_int(summary.get("customers_out"))
                or self._to_int(summary.get("cust_a"))
                or self._to_int(summary.get("totalCustAffected"))
                or self._to_int(summary.get("total_customers_out"))
            )

        if total_served is None:
            total_served = (
                self._to_int(summary.get("customersServed"))
                or self._to_int(summary.get("customers_served"))
                or self._to_int(summary.get("cust_s"))
                or self._to_int(summary.get("totalCustServed"))
                or self._to_int(summary.get("total_customers_served"))
            )

        if outage_events is None:
            outage_events = (
                self._to_int(summary.get("numOutages"))
                or self._to_int(summary.get("outageCount"))
                or self._to_int(summary.get("outage_events"))
                or self._to_int(summary.get("total_outages"))
            )

        return (total_out or 0), total_served, outage_events

    # -------------------------------------------------
    # Boundaries normalization (county-level)
    # -------------------------------------------------

    def _looks_like_boundaries(self, js: Any) -> bool:
        if not isinstance(js, list) or not js:
            return False
        first = js[0]
        if not isinstance(first, dict):
            return False
        b = first.get("boundaries")
        return isinstance(b, list)

    def _normalize_boundaries(self, boundaries_js: Any) -> List[Dict[str, Any]]:
        if not isinstance(boundaries_js, list):
            return []

        records: List[Dict[str, Any]] = []
        state = self._infer_state()

        for group in boundaries_js:
            if not isinstance(group, dict):
                continue

            items = group.get("boundaries")
            if not isinstance(items, list):
                continue

            # ✅ key that tells you where the county/city label lives
            name_field = group.get("nameField")
            if isinstance(name_field, str):
                name_field = name_field.strip() or None
            else:
                name_field = None

            for row in items:
                if not isinstance(row, dict):
                    continue

                # ✅ robust name resolution
                raw_name = row.get("name")
                if raw_name is None and name_field:
                    raw_name = row.get(name_field)

                # common fallbacks
                if raw_name is None:
                    raw_name = row.get("NAME") or row.get("Name") or row.get("county") or row.get("County")

                if raw_name is None:
                    continue

                name = str(raw_name).strip()
                if not name:
                    continue

                customers_out = (
                    self._to_int(row.get("customersOutNow"))
                    or self._to_int(row.get("customersOut"))
                    or self._to_int(row.get("customers_out"))
                    or 0
                )
                customers_served = (
                    self._to_int(row.get("customersServed"))
                    or self._to_int(row.get("customers_served"))
                )

                records.append({
                    "state": state,
                    "area_name": name,
                    "county_name": name,

                    "customers_out": int(customers_out or 0),
                    "customers_served": customers_served,
                    "outage_events": None,

                    "etr": None,
                    "start_time": None,
                    "percent_customers_out": None,

                    "source_type": "kubra_v2_boundaries",
                    "geom": None,
                    "raw": row,
                })

        return records


    @staticmethod
    def _totals_from_area_records(records: List[Dict[str, Any]]) -> Tuple[int, Optional[int]]:
        total_out = 0
        served_sum = 0
        served_seen = False

        for r in records:
            total_out += int(r.get("customers_out") or 0)
            cs = r.get("customers_served")
            if cs is not None:
                served_seen = True
                served_sum += int(cs)

        return total_out, (served_sum if served_seen else None)

    # -------------------------------------------------
    # Outages normalization (point-level)
    # -------------------------------------------------

    def _normalize_outages(self, outages: Any) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []

        items: Any = None
        if isinstance(outages, list):
            items = outages
        elif isinstance(outages, dict):
            if isinstance(outages.get("outages"), list):
                items = outages["outages"]
            elif isinstance(outages.get("features"), list):
                items = outages["features"]

        if not isinstance(items, list):
            return out

        state = self._infer_state()

        for item in items:
            if not isinstance(item, dict):
                continue

            attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else item
            geom = item.get("geometry") if isinstance(item.get("geometry"), dict) else item.get("geom")

            cust = (
                attrs.get("customersOut") or attrs.get("customers_out") or
                attrs.get("cust_a") or attrs.get("custAffected") or
                attrs.get("customersAffected") or
                attrs.get("customersOutNow")
            )
            customers_out = self._to_int(cust)

            # IMPORTANT:
            # These fields are often neighborhood/circuit/outage labels, not counties.
            # Keep them, but DO NOT map into area_name/county_name.
            location_name = (
                attrs.get("area") or attrs.get("areaName") or attrs.get("name") or attrs.get("outageName")
            )

            out.append({
                "state": state,

                "customers_out": customers_out,
                "outage_id": attrs.get("id") or attrs.get("outageId") or attrs.get("outage_id") or attrs.get("outageRecID"),

                "location_name": location_name,   # <-- safe display label
                "county_name": None,              # <-- explicitly not a county feed
                "area_name": None,                # <-- prevents runner from treating it as county

                "cause": attrs.get("cause"),
                "etr": attrs.get("etr") or attrs.get("estimatedRestorationTime") or attrs.get("estimatedTimeOfRestoral"),
                "start_time": attrs.get("startTime") or attrs.get("start_time") or attrs.get("outageStartTime"),
                "status": attrs.get("status") or attrs.get("outageWorkStatus"),
                "source_type": "kubra_v2_outages",
                "geom": geom or attrs.get("outagePoint"),
                "raw": item,
            })

        return out


    # -------------------------------------------------
    # Unified public API
    # -------------------------------------------------

    def fetch_formatted(self) -> Dict[str, Any]:
        summary = self.fetch_summary_raw()

        # Prefer boundaries (county-level) when configured + valid
        boundaries_records: Optional[List[Dict[str, Any]]] = None
        if self.boundaries_url:
            try:
                braw = self.fetch_boundaries_raw()
                if self._looks_like_boundaries(braw):
                    br = self._normalize_boundaries(braw)
                    if br:
                        boundaries_records = br
            except Exception:
                boundaries_records = None

        # Totals from summary as baseline
        total_out, total_served, outage_events = self._extract_totals(summary)

        if boundaries_records:
            # More accurate totals for county summary feeds
            b_out, b_served = self._totals_from_area_records(boundaries_records)
            total_out = b_out
            if b_served is not None:
                total_served = b_served

            data: Any = boundaries_records
            # outage event count generally not provided by boundaries.json
            # leave whatever summary had (often None)
            return {
                "utility": self.utility,
                "region": self.region,
                "data": data,
                "total_customers_out": total_out,
                "total_customers_served": total_served,
                "outage_events": outage_events,
            }

        # Fallback: outages list (point-level)
        outages = self.fetch_outages_raw()
        normalized = self._normalize_outages(outages)

        if outage_events is None:
            if normalized:
                outage_events = len(normalized)
            elif isinstance(outages, list):
                outage_events = len(outages)
            elif isinstance(outages, dict):
                if isinstance(outages.get("outages"), list):
                    outage_events = len(outages["outages"])
                elif isinstance(outages.get("features"), list):
                    outage_events = len(outages["features"])

        data: Any = normalized if normalized else {"outageSummary": summary, "outages": outages}

        return {
            "utility": self.utility,
            "region": self.region,
            "data": data,
            "total_customers_out": total_out,
            "total_customers_served": total_served,
            "outage_events": outage_events,
        }