from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from core.registry.base_collectors.client_base import BaseOutageClient


class SienaTechBaseClient(BaseOutageClient):
    """
    SienaTech / Siena WebMaps JSON family.

    Typical endpoint:
      https://cache.sienatech.com/apex/siena_ords/webmaps/data/<UTILITY_CODE>/OUTAGE

    Expected behavior:
      - Payload totals live at: raw["reportData"]["summary"]
      - Area rollups live at: raw["reportData"]["reports"][...]["polygons"][...]
      - Individual outages live at: raw["outageData"]["outages"][...]

    Config keys (per utility):
      - utility (string)
      - region  (string; e.g. "GA" or "GA_SC" etc.)
      - data_url (string)
      - optional: report_name_preference (list[str]) default ["County"]
      - optional: include_incidents (bool) default False  (keep False to avoid double counting)
    """

    def __init__(
        self,
        utility: str,
        region: str,
        data_url: str,
        *,
        report_name_preference: Optional[List[str]] = None,
        include_incidents: bool = False,
    ) -> None:
        super().__init__(utility=utility, region=region)
        self.data_url = data_url
        self.report_name_preference = report_name_preference or ["County"]
        self.include_incidents = bool(include_incidents)

    def fetch_raw(self) -> Any:
        r = self.session.get(self.data_url, timeout=20)
        # Handle Siena-specific errors gracefully (420, 500 etc)
        if r.status_code >= 400:
            return {"reportData": {"summary": {"affected": 0, "accounts": 0, "outages": 0}, "reports": []}}
        r.raise_for_status()
        return r.json()

    # -----------------------------
    # Totals
    # -----------------------------
    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        """
        Returns: (total_customers_out, total_customers_served, outage_events)
        """
        if not isinstance(raw, dict):
            return 0, None, None

        summary = (
            (raw.get("reportData") or {}).get("summary")
            if isinstance(raw.get("reportData"), dict)
            else None
        )

        if not isinstance(summary, dict):
            return 0, None, None

        total_out = summary.get("affected")
        served = summary.get("accounts")
        events = summary.get("outages")

        total_out_i = self._to_int(total_out)
        served_i = self._to_int_or_none(served)
        events_i = self._to_int_or_none(events)
        return total_out_i, served_i, events_i

    # -----------------------------
    # Normalized rows
    # -----------------------------
    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        """
        Primary normalized rows come from polygons under the preferred report(s).
        These are your per-county/per-area breakdown that aggregation expects.

        Row shape (matches your aggregator conventions):
          {
            "state": <optional>,
            "area_name": <string>,
            "county_name": <string|None>,
            "customers_out": <int>,
            "customers_served": <int|None>,
            "outage_events": <int|None>,
            "etr": <string|None>,
            "start_time": <string|None>,
            "percent_customers_out": <float|None>,
            "source_type": "vendor_json",
            "raw": <dict>
          }
        """
        if not isinstance(raw, dict):
            return []

        report_data = raw.get("reportData")
        if not isinstance(report_data, dict):
            return []

        reports = report_data.get("reports")
        if not isinstance(reports, list):
            reports = []

        # Choose the first report whose name matches preference list (case-insensitive),
        # else fall back to the first report with polygons.
        chosen_report: Optional[Dict[str, Any]] = None
        pref = [p.strip().lower() for p in self.report_name_preference if isinstance(p, str) and p.strip()]

        for want in pref:
            for rep in reports:
                if isinstance(rep, dict) and str(rep.get("name") or "").strip().lower() == want:
                    chosen_report = rep
                    break
            if chosen_report:
                break

        if chosen_report is None:
            for rep in reports:
                if isinstance(rep, dict) and isinstance(rep.get("polygons"), list):
                    chosen_report = rep
                    break

        rows: List[Dict[str, Any]] = []

        if chosen_report and isinstance(chosen_report.get("polygons"), list):
            for poly in chosen_report["polygons"]:
                if not isinstance(poly, dict):
                    continue

                area_name = str(poly.get("name") or "Unknown").strip() or "Unknown"

                customers_out = self._to_int(poly.get("affected"))
                served_opt = self._to_int_or_none(poly.get("accounts"))
                events_opt = self._to_int_or_none(poly.get("outages") or poly.get("outageCount"))

                # Siena polygons sometimes provide per-area etor/outageStart
                etr = poly.get("etor")
                outage_start = poly.get("outageStart")

                # percentAffected may exist at polygon level; if absent, compute if possible
                pct = poly.get("percentAffected")
                pct_f: Optional[float] = None
                if pct is not None:
                    try:
                        pct_f = float(pct)
                    except Exception:
                        pct_f = None
                else:
                    if served_opt and served_opt > 0:
                        pct_f = round((customers_out / served_opt) * 100.0, 4)

                rows.append(
                    {
                        "state": None,  # region->state attribution handled by Aggregation (default_state or ratios)
                        "area_name": area_name,
                        "county_name": area_name,  # these are counties in your example
                        "customers_out": customers_out,
                        "customers_served": served_opt,
                        "outage_events": events_opt,
                        "etr": etr if isinstance(etr, str) else None,
                        "start_time": outage_start if isinstance(outage_start, str) else None,
                        "percent_customers_out": pct_f,
                        "source_type": "vendor_json",
                        "raw": poly,
                    }
                )

        # Optional: include incident rows (NOT recommended for area rollups; good for debugging)
        if self.include_incidents:
            outage_data = raw.get("outageData")
            if isinstance(outage_data, dict) and isinstance(outage_data.get("outages"), list):
                for inc in outage_data["outages"]:
                    if not isinstance(inc, dict):
                        continue
                    # Make these clearly "incident" style so they won't be mistaken for counties
                    rows.append(
                        {
                            "state": None,
                            "area_name": f"INCIDENT:{inc.get('id')}",
                            "county_name": inc.get("county"),
                            "customers_out": self._to_int(inc.get("customersAffected")),
                            "customers_served": None,
                            "outage_events": 1,
                            "etr": inc.get("etor") if isinstance(inc.get("etor"), str) else None,
                            "start_time": inc.get("outageStart") if isinstance(inc.get("outageStart"), str) else None,
                            "percent_customers_out": None,
                            "source_type": "vendor_json",
                            "raw": inc,
                        }
                    )

        return rows
