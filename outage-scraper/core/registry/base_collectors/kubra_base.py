# collectors/kubra_base.py
from __future__ import annotations

from typing import Any, Dict, Optional, List, Tuple

from core.registry.base_collectors.client_base import BaseOutageClient

import requests
from datetime import datetime
from typing import Optional, Tuple, List


class BaseKubraClient(BaseOutageClient):
    """
    Generic client for KUBRA-powered outage maps.

    Construct this with config loaded from JSON, e.g.:
        client = BaseKubraClient(
            instance_id="7b38c047-7950-444b-a25c-9b3e5ab986eb",
            view_id="67b44af5-3847-4ca3-9f4e-9190aac343d6",
            utility_name="Georgia Power",
            region="GA",
            summary_index=1,
            thematic_index=None,
        )

    Public API:
        - fetch_formatted() -> {
              "utility": str,
              "region": str,
              "data": list|dict,
              "total_customers_out": int,
              "total_customers_served": int|None,
              "outage_events": int|None,
            }
    """

    def __init__(
        self,
        instance_id: str,
        view_id: str,
        utility_name: str,
        region: str,
        summary_index: int = 1,
        thematic_index: Optional[int] = None,
        totals_index: Optional[int] = None,
        verify_ssl: bool = True,
    ) -> None:
        if not instance_id or not view_id:
            raise ValueError("BaseKubraClient requires instance_id and view_id")

        self.instance_id = instance_id
        self.view_id = view_id
        self.utility_name = utility_name
        self.region = region
        self.summary_index = summary_index
        self.thematic_index = thematic_index
        self.totals_index = totals_index

        self.verify_ssl = verify_ssl
        self._cached_base_path: Optional[str] = None
        self._cached_summary_index: Optional[int] = None
        super().__init__(utility=utility_name, region=region)

    def _build_session(self) -> requests.Session:
        return self._browser_session(verify_ssl=self.verify_ssl)

    def fetch_raw(self) -> Any:
        """Config-driven clients override or use fetch_formatted()."""
        return {}

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        """Override in your client or use fetch_formatted()."""
        return (0, None, None)

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        """Override in your client or use fetch_formatted()."""
        return []

    # -------------------------------------------------
    # HTTP / session
    # -------------------------------------------------

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/123.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            # Most KUBRA stacks are fine with generic Origin/Referer;
            # override in a subclass if you hit CORS issues.
            "Origin": "https://kubra.io",
            "Referer": "https://kubra.io",
        })
        return s

    # -------------------------------------------------
    # KUBRA URL helpers
    # -------------------------------------------------

    def _current_state_url(self) -> str:
        return (
            "https://kubra.io/stormcenter/api/v1/stormcenters/"
            f"{self.instance_id}/views/{self.view_id}/currentState"
        )

    def _get_interval_generation_path(self) -> str:
        """
        Ask currentState for data.interval_generation_data, which looks like:
        'data/<GUID-...>'.

        This is where all the summary/thematic files live.
        """
        if self._cached_base_path:
            return self._cached_base_path

        resp = self.session.get(self._current_state_url(), timeout=10)
        if not resp.ok:
            raise RuntimeError(
                f"KUBRA currentState failed: {resp.status_code} {resp.reason} "
                f"body={resp.text[:300]!r}"
            )

        js = resp.json()
        fragment = js.get("data", {}).get("interval_generation_data")
        if not fragment:
            raise RuntimeError(
                "KUBRA currentState missing data.interval_generation_data"
            )

        fragment = fragment.lstrip("/")
        self._cached_base_path = fragment
        return fragment

    def _make_summary_url(self, base_path: str, index: int) -> str:
        return f"https://kubra.io/{base_path}/public/summary-{index}/data.json"

    def _make_thematic_url(self, base_path: str, index: int) -> str:
        return (
            f"https://kubra.io/{base_path}/public/"
            f"thematic-{index}/thematic_areas.json"
        )

    # -------------------------------------------------
    # Summary handling (with index auto-detect)
    # -------------------------------------------------

    def _looks_like_summary(self, js: Dict[str, Any]) -> bool:
        """
        Heuristic check that a JSON blob looks like KUBRA summary data.
        """
        sfd = js.get("summaryFileData")
        if not isinstance(sfd, dict):
            return False

        totals = sfd.get("totals")
        if not isinstance(totals, list) or not totals:
            return False

        t0 = totals[0]
        if not isinstance(t0, dict):
            return False

        # Expect at least one of these
        return any(k in t0 for k in ("total_cust_a", "total_cust_s", "total_outages"))
    
    def fetch_summary_raw(self) -> Dict[str, Any]:
        """
        Fetch the freshest working summary-N/data.json.

        Strategy:
          • Try cached index first.
          • Otherwise probe indices 1–5.
          • Keep all valid summaries.
          • Choose the one with the latest date_generated.
        """
        base_path = self._get_interval_generation_path()

        # ---------- 1) Try cached first ----------
        if self._cached_summary_index is not None:
            url = self._make_summary_url(base_path, self._cached_summary_index)
            resp = self.session.get(url, timeout=10)

            if resp.ok:
                js = resp.json()
                if self._looks_like_summary(js):
                    return js

            # fallback to probing if cache is stale
            self._cached_summary_index = None

        # ---------- 2) Probe a small range ----------
        candidates: List[Tuple[int, Dict[str, Any], Optional[datetime]]] = []

        for idx in [self.summary_index, 1, 2, 3, 4, 5]:
            if idx is None:
                continue

            url = self._make_summary_url(base_path, idx)
            resp = self.session.get(url, timeout=10)

            if not resp.ok:
                continue

            js = resp.json()
            if not self._looks_like_summary(js):
                continue

            dg = self._parse_date_generated(js)
            candidates.append((idx, js, dg))

        if not candidates:
            raise RuntimeError("Could not find valid KUBRA summary-N/data.json")

        # ---------- 3) Pick the freshest ----------
        candidates.sort(key=lambda t: (t[2] is not None, t[2]), reverse=True)

        best_idx, best_js, _ = candidates[0]
        self._cached_summary_index = best_idx

        return best_js


    # -------------------------------------------------
    # Thematic (county/area-level) handling
    # -------------------------------------------------

    def fetch_thematic_raw(self) -> Dict[str, Any]:
        """
        Fetch thematic-N/thematic_areas.json payload, if thematic_index is set.
        """
        if self.thematic_index is None:
            raise RuntimeError("No thematic_index configured for this client")

        base_path = self._get_interval_generation_path()

        tried = set()
        candidates = [self.thematic_index, 5, 4, 3]

        for idx in candidates:
            if idx in tried:
                continue
            tried.add(idx)

            url = self._make_thematic_url(base_path, idx)
            resp = self.session.get(url, timeout=10)
            if not resp.ok:
                continue

            js = resp.json()
            # thematic files are less structured; we mostly just trust
            # that if we got 200 + JSON, it's the right thing
            return js

        raise RuntimeError("Could not find working KUBRA thematic-N/thematic_areas.json")

    def _normalize_thematic(self, thematic: Dict[str, Any]) -> List[Dict[str, Any]]:
        areas = thematic.get("file_data", []) or []
        out: List[Dict[str, Any]] = []

        for item in areas:
            desc = item.get("desc", {}) or {}
            hierarchy = (desc.get("hierarchy") or {}) if isinstance(desc.get("hierarchy"), dict) else {}

            state = hierarchy.get("state") or (self.region if len(self.region) == 2 else None)

            # This is the display label KUBRA wants you to show
            area_name = desc.get("name") or item.get("title") or "area"

            # If county exists, use it. Otherwise don't pretend.
            county = hierarchy.get("county") or hierarchy.get("parish")  # some states use parish
            if isinstance(county, str):
                county = county.strip() or None

            cust_a = 0
            try:
                cust_a = int((desc.get("cust_a") or {}).get("val", 0) or 0)
            except (TypeError, ValueError):
                cust_a = 0

            cust_s = None
            try:
                cust_s = int(desc.get("cust_s"))
            except (TypeError, ValueError):
                cust_s = None

            n_out = desc.get("n_out")

            out.append({
                "state": state,
                "area_name": area_name,
                "county_name": county,   # <-- only if truly county

                "customers_out": cust_a,
                "customers_served": cust_s,
                "outage_events": n_out,

                "percent_customers_out": ((desc.get("percent_cust_a") or {}).get("val")),
                "etr": desc.get("etr"),
                "etr_confidence": desc.get("etr_confidence"),
                "start_time": desc.get("start_time"),

                "source_type": "kubra_thematic",
                "geom": item.get("geom"),
                "raw": item,
            })

        return out

    # -------------------------------------------------
    # Totals extraction + unified public API
    # -------------------------------------------------

    def _extract_totals(
        self,
        summary: Dict[str, Any],
    ) -> tuple[int, Optional[int], Optional[int]]:
        """
        Pull (total_customers_out, total_customers_served, outage_events)
        from a standard KUBRA summary payload.

        If self.totals_index is set (e.g. Ameren IL vs MO), we use that
        entry from the totals list; otherwise we default to index 0.
        """
        summary_data = summary.get("summaryFileData", {})
        totals_list = summary_data.get("totals", []) or []

        total_out = 0
        total_served: Optional[int] = None
        outage_events: Optional[int] = None

        if totals_list:
            # choose which totals block to use
            idx = self.totals_index if self.totals_index is not None else 0
            if idx < 0 or idx >= len(totals_list):
                # safety: fall back to 0 if misconfigured
                idx = 0

            t0 = totals_list[idx]

            # active customers out
            try:
                total_out = int((t0.get("total_cust_a") or {}).get("val", 0) or 0)
            except (TypeError, ValueError):
                total_out = 0

            # total customers served
            try:
                total_served = int(t0.get("total_cust_s"))
            except (TypeError, ValueError):
                total_served = None

            # outage "events"
            try:
                outage_events = int(t0.get("total_outages", 0) or 0)
            except (TypeError, ValueError):
                outage_events = None

        return total_out, total_served, outage_events

    def fetch_formatted(self) -> Dict[str, Any]:
        """
        Fetch + normalize into your unified format:

            {
              "utility": str,
              "region": str,
              "data": [... thematic areas ...] OR raw summary,
              "total_customers_out": int,
              "total_customers_served": int|None,
              "outage_events": int|None,
            }
        """
        summary = self.fetch_summary_raw()
        total_out, total_served, outage_events = self._extract_totals(summary)

        if self.thematic_index is not None:
            try:
                thematic = self.fetch_thematic_raw()
                data: Any = self._normalize_thematic(thematic)
            except Exception:
                # if thematic fails, degrade gracefully to summary-only
                data = summary
        else:
            data = summary

        return {
            "utility": self.utility_name,
            "region": self.region,
            "data": data,
            "total_customers_out": total_out,
            "total_customers_served": total_served,
            "outage_events": outage_events,
        }

    def _parse_date_generated(self, js: Dict[str, Any]) -> Optional[datetime]:
        sfd = js.get("summaryFileData", {})
        dg = sfd.get("date_generated")

        if not dg:
            return None

        try:
            # convert ...Z into +00:00 for fromisoformat
            if dg.endswith("Z"):
                dg = dg[:-1] + "+00:00"
            return datetime.fromisoformat(dg)
        except Exception:
            return None
