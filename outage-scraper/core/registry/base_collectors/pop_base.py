# core/base_collectors/osi_pop_base.py (or wherever you keep it)
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional, List, Tuple

import requests
import urllib3

from core.registry.base_collectors.client_base import BaseOutageClient


@dataclass(frozen=True)
class OsiPopFieldMap:
    # summary row fields
    affected: str = "affectedCount"
    served: str = "totalCount"
    area_name: str = "summaryFieldValue"
    # optional / informational
    service_type: str = "serviceType"
    summary_field: str = "summaryField"


class BasePopClient(BaseOutageClient):
    """
    Base client for OSI Public Outage Portal (POP) JSON endpoints.

    Typical endpoints:
      - summary: {base_url}/POP/model/PopOutageSummary?ServiceType=Electric
      - outages: {base_url}/POP/model/PopOutage?ServiceType=Electric

    Contract:
      - Summary is authoritative for totals + canonical area records.
      - Outages is optional; used only for outage_events count (len(list)).
    """

    def __init__(
        self,
        *,
        utility: str,
        region: str,
        base_url: str,
        service_type: str = "Electric",
        timeout_s: int = 30,
        field_map: Optional[Dict[str, str]] = None,
        verify_ssl: bool = True,
    ) -> None:
        # Must be set before BaseOutageClient.__init__ so _build_session sees it.
        self.verify_ssl = bool(verify_ssl)

        super().__init__(utility=utility, region=region)

        self.base_url = str(base_url).rstrip("/")
        self.service_type = str(service_type).strip() or "Electric"
        self.timeout_s = int(timeout_s)

        fm = field_map or {}
        self.fm = OsiPopFieldMap(
            affected=fm.get("affected", "affectedCount"),
            served=fm.get("served", "totalCount"),
            area_name=fm.get("area_name", "summaryFieldValue"),
            service_type=fm.get("service_type", "serviceType"),
            summary_field=fm.get("summary_field", "summaryField"),
        )

    # --------------------------------------------------
    # Session
    # --------------------------------------------------

    def _build_session(self) -> requests.Session:
        s = requests.Session()

        if not self.verify_ssl:
            s.verify = False
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

        s.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/123.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en-US,en;q=0.9",
            }
        )
        return s

    # --------------------------------------------------
    # URLs
    # --------------------------------------------------

    def _summary_url(self) -> str:
        return f"{self.base_url}/POP/model/PopOutageSummary?ServiceType={self.service_type}"

    def _outages_url(self) -> str:
        return f"{self.base_url}/POP/model/PopOutage?ServiceType={self.service_type}"

    # --------------------------------------------------
    # Helpers - using inherited from BaseOutageClient
    # --------------------------------------------------

    # --------------------------------------------------
    # Fetch
    # --------------------------------------------------

    def fetch_raw(self) -> Dict[str, Any]:
        # IMPORTANT: do NOT pass verify=... here; session.verify controls TLS behavior.
        r1 = self.session.get(self._summary_url(), timeout=self.timeout_s)
        r1.raise_for_status()
        summary = r1.json()

        outages: Any = None
        try:
            r2 = self.session.get(self._outages_url(), timeout=self.timeout_s)
            r2.raise_for_status()
            outages = r2.json()
        except Exception:
            outages = None

        return {
            "summary": summary,
            "outages": outages,
            "meta": {
                "source_type": "osi_pop",
                "base_url": self.base_url,
                "service_type": self.service_type,
                "verify_ssl": self.verify_ssl,
                "fetched_at": datetime.now(timezone.utc).isoformat(),
            },
        }

    # --------------------------------------------------
    # Totals
    # --------------------------------------------------

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        if not isinstance(raw, dict):
            return 0, None, None

        summary = raw.get("summary")
        outages = raw.get("outages")

        total_out = 0
        total_served = 0

        if isinstance(summary, list):
            for row in summary:
                if not isinstance(row, dict):
                    continue
                total_out += self._to_int(row.get(self.fm.affected))
                total_served += self._to_int(row.get(self.fm.served))

        outage_events: Optional[int] = None
        if isinstance(outages, list):
            outage_events = len(outages)

        return total_out, (total_served if total_served > 0 else None), outage_events

    # --------------------------------------------------
    # Normalize
    # --------------------------------------------------

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        if not isinstance(raw, dict):
            return []

        summary = raw.get("summary")
        if not isinstance(summary, list):
            return []

        records: List[Dict[str, Any]] = []

        for row in summary:
            if not isinstance(row, dict):
                continue

            area_name = self._clean_name(row.get(self.fm.area_name))
            customers_out = self._to_int(row.get(self.fm.affected))
            customers_served = self._to_int(row.get(self.fm.served))

            pct_out: Optional[float] = None
            if customers_served > 0:
                pct_out = round((customers_out / customers_served) * 100.0, 6)

            records.append(
                {
                    "state": None,  # POP summaries are often multi-state / not per-row state
                    "area_name": area_name,
                    "county_name": None,
                    "customers_out": customers_out,
                    "customers_served": (customers_served if customers_served > 0 else None),
                    "outage_events": None,
                    "etr": None,
                    "start_time": None,
                    "percent_customers_out": pct_out,
                    "source_type": "osi_pop_summary",
                    "raw": row,
                }
            )

        return records