# base_collectors/omswebmap_base.py
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests
import xml.etree.ElementTree as ET
import urllib3

from core.registry.base_collectors.client_base import BaseOutageClient

NS_TEMPURI = "http://tempuri.org/"
NS = {"t": NS_TEMPURI}


def _strip(s: Optional[str]) -> str:
    return (s or "").strip()


def _safe_int(x: Any) -> int:
    try:
        if x is None:
            return 0
        s = str(x).strip()
        if s == "":
            return 0
        return int(float(s))
    except Exception:
        return 0


def _safe_float(x: Any) -> Optional[float]:
    try:
        if x is None:
            return None
        s = str(x).strip()
        if s == "":
            return None
        return float(s)
    except Exception:
        return None


def _get_or_post_xml(
    session: requests.Session,
    url: str,
    timeout_s: int,
    verify_tls: bool,
) -> str:
    """
    Many ASMX endpoints allow GET; some require POST.
    We try GET first; if not OK, try POST with empty body.
    """
    headers = {
        "Accept": "application/xml,text/xml,*/*",
    }

    # Try GET
    try:
        r = session.get(url, headers=headers, timeout=timeout_s, verify=verify_tls)
        if r.status_code == 200 and r.text.strip():
            return r.text
    except Exception:
        pass

    # Fallback POST (some servers 405 on GET)
    r = session.post(
        url,
        headers={**headers, "Content-Type": "application/x-www-form-urlencoded"},
        data="",
        timeout=timeout_s,
        verify=verify_tls,
    )
    r.raise_for_status()
    return r.text


def _parse_shape_points(shape: str, max_points: int = 0) -> List[Tuple[float, float]]:
    """
    Shape format: "-89.246,34.496;-89.246,34.496;..."
    Returns list of (lon, lat).
    """
    shape = _strip(shape)
    if not shape:
        return []

    pts: List[Tuple[float, float]] = []
    for part in shape.split(";"):
        part = part.strip()
        if not part or "," not in part:
            continue
        lon_s, lat_s = part.split(",", 1)
        try:
            pts.append((float(lon_s), float(lat_s)))
        except Exception:
            continue

    if max_points and len(pts) > max_points:
        stride = max(1, len(pts) // max_points)
        pts = pts[::stride]

    return pts


@dataclass(frozen=True)
class OmsWebMapMobileFieldMap:
    # GetAllOutages fields
    outages_container: str = "Outages"
    outage_item: str = "MobileOutage"
    outage_time: str = "OutageTime"
    case_number: str = "CaseNumber"
    # NOTE: many feeds misspell this as CutomersAffected
    customers_affected: str = "CutomersAffected"
    customers_affected_alt: str = "CustomersAffected"
    restoration_time: str = "RestorationTime"
    case_status: str = "CaseStatus"
    cause: str = "Cause"
    x_lon: str = "X"
    y_lat: str = "Y"

    # totals
    total_cust_affected: str = "TotalCustAffected"
    total_customers: str = "TotalCustomers"

    # GetAllCounties fields
    county_item: str = "MobileCounty"
    county_name: str = "CountyName"
    county_served: str = "CustomersServed"
    county_affected: str = "CustomersAffected"
    county_shape: str = "Shape"


class BaseOmsWebMapMobileClient(BaseOutageClient):
    """
    For OMSWebMap/MobileMap ASMX endpoints where you want:
      - deterministic outage events from /GetAllOutages
      - county breakdown from /GetAllCounties

    Config expectation (simple):
      id, utility, region, data_url

    Where data_url is the BASE asmx endpoint:
      https://webmap.tippahepa.com/OMSWebMap/MobileMap/OMSMobileService.asmx
    """

    def __init__(
        self,
        *,
        utility_name: str,
        region: str,
        data_url: str,                       # BASE asmx URL
        state_code: Optional[str] = None,
        field_map: Optional[Dict[str, str]] = None,
        timeout_s: int = 15,
        verify_tls: bool = True,
        include_shapes: bool = False,
        shape_max_points: int = 0,
        verify_ssl: bool = True,
    ) -> None:
        # Must be set BEFORE super().__init__() because _build_session() uses them
        self.verify_ssl = verify_ssl
        self.data_url = data_url.rstrip("/")
        super().__init__(utility=utility_name, region=region)
        self.state_code = state_code

        fm = field_map or {}
        self.fm = OmsWebMapMobileFieldMap(
            outages_container=fm.get("outages_container", "Outages"),
            outage_item=fm.get("outage_item", "MobileOutage"),
            outage_time=fm.get("outage_time", "OutageTime"),
            case_number=fm.get("case_number", "CaseNumber"),
            customers_affected=fm.get("customers_affected", "CutomersAffected"),
            customers_affected_alt=fm.get("customers_affected_alt", "CustomersAffected"),
            restoration_time=fm.get("restoration_time", "RestorationTime"),
            case_status=fm.get("case_status", "CaseStatus"),
            cause=fm.get("cause", "Cause"),
            x_lon=fm.get("x_lon", "X"),
            y_lat=fm.get("y_lat", "Y"),
            total_cust_affected=fm.get("total_cust_affected", "TotalCustAffected"),
            total_customers=fm.get("total_customers", "TotalCustomers"),
            county_item=fm.get("county_item", "MobileCounty"),
            county_name=fm.get("county_name", "CountyName"),
            county_served=fm.get("county_served", "CustomersServed"),
            county_affected=fm.get("county_affected", "CustomersAffected"),
            county_shape=fm.get("county_shape", "Shape"),
        )

        self.timeout_s = int(timeout_s)
        self.verify_tls = bool(verify_ssl)
        self.include_shapes = bool(include_shapes)
        self.shape_max_points = int(shape_max_points)

    def _build_session(self) -> requests.Session:
        s = self._browser_session(verify_ssl=self.verify_ssl)
        s.headers.update({
            "Accept": "application/xml,text/xml,*/*",
        })
        return s

    def _extract_totals(
        self, raw: Any
    ) -> Tuple[int, Optional[int], Optional[int]]:
        return (0, None, None)

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        return []

    # ----------------- urls -----------------

    def _url_get_all_outages(self) -> str:
        return f"{self.data_url}/GetAllOutages"

    def _url_get_all_counties(self) -> str:
        return f"{self.data_url}/GetAllCounties"

    # ----------------- fetch -----------------

    def fetch_raw(self) -> Dict[str, Any]:
        outages_xml = _get_or_post_xml(
            self.session,
            self._url_get_all_outages(),
            timeout_s=self.timeout_s,
            verify_tls=self.verify_tls,
        )
        counties_xml = _get_or_post_xml(
            self.session,
            self._url_get_all_counties(),
            timeout_s=self.timeout_s,
            verify_tls=self.verify_tls,
        )

        return {
            "source_type": "omswebmap_mobilemap",
            "data_url": self.data_url,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "xml": {
                "GetAllOutages": outages_xml,
                "GetAllCounties": counties_xml,
            },
        }

    # ----------------- parse helpers -----------------

    def _parse_get_all_outages(self, xml_text: str) -> Tuple[int, int, List[Dict[str, Any]]]:
        """
        Returns: (total_customers_out, total_customers_served, outage_events[])
        """
        xml_text = xml_text.lstrip("\ufeff").strip()
        root = ET.fromstring(xml_text)

        total_out = _safe_int(root.findtext(f"t:{self.fm.total_cust_affected}", default="0", namespaces=NS))
        total_served = _safe_int(root.findtext(f"t:{self.fm.total_customers}", default="0", namespaces=NS))

        events: List[Dict[str, Any]] = []

        # Navigate to outages list: <Outages><MobileOutage>...</MobileOutage></Outages>
        for mo in root.findall(f".//t:{self.fm.outages_container}/t:{self.fm.outage_item}", NS):
            case_number = _strip(mo.findtext(f"t:{self.fm.case_number}", default="", namespaces=NS))

            affected_raw = mo.findtext(f"t:{self.fm.customers_affected}", default=None, namespaces=NS)
            if affected_raw is None:
                affected_raw = mo.findtext(f"t:{self.fm.customers_affected_alt}", default="0", namespaces=NS)
            customers_out = _safe_int(affected_raw)

            lon = _safe_float(mo.findtext(f"t:{self.fm.x_lon}", default="", namespaces=NS))
            lat = _safe_float(mo.findtext(f"t:{self.fm.y_lat}", default="", namespaces=NS))

            ev = {
                "state": self.state_code,
                "area_name": None,
                "county_name": None,
                "customers_out": customers_out,
                "customers_served": None,
                "outage_events": 1,

                "etr": _strip(mo.findtext(f"t:{self.fm.restoration_time}", default="", namespaces=NS)) or None,
                "start_time": _strip(mo.findtext(f"t:{self.fm.outage_time}", default="", namespaces=NS)) or None,
                "percent_customers_out": None,

                "source_type": "omswebmap_mobilemap",
                "geom": {"lat": lat, "lng": lon} if (lat is not None and lon is not None) else None,
                "raw": {
                    "case_number": case_number,
                    "case_status": _strip(mo.findtext(f"t:{self.fm.case_status}", default="", namespaces=NS)) or None,
                    "cause": _strip(mo.findtext(f"t:{self.fm.cause}", default="", namespaces=NS)) or None,
                },
                "event_key": case_number or None,
            }

            # Skip pure-empty rows
            if not ev["event_key"] and customers_out == 0 and ev["geom"] is None:
                continue

            events.append(ev)

        return total_out, total_served, events

    def _parse_get_all_counties(self, xml_text: str) -> List[Dict[str, Any]]:
        """
        Returns county-level records list, in the same normalized "data" record shape.
        """
        xml_text = xml_text.lstrip("\ufeff").strip()
        root = ET.fromstring(xml_text)

        records: List[Dict[str, Any]] = []
        for mc in root.findall(f".//t:{self.fm.county_item}", NS):
            county = _strip(mc.findtext(f"t:{self.fm.county_name}", default="", namespaces=NS)) or "Unknown"
            served = _safe_int(mc.findtext(f"t:{self.fm.county_served}", default="0", namespaces=NS))
            out = _safe_int(mc.findtext(f"t:{self.fm.county_affected}", default="0", namespaces=NS))
            shape = _strip(mc.findtext(f"t:{self.fm.county_shape}", default="", namespaces=NS))

            rec: Dict[str, Any] = {
                "state": self.state_code,
                "area_name": county,
                "county_name": county,
                "customers_out": out,
                "customers_served": served if served > 0 else None,
                "outage_events": None,
                "etr": None,
                "start_time": None,
                "percent_customers_out": (out / served) if served else None,
                "source_type": "omswebmap_mobilemap",
                "geom": None,
                "raw": None,
                "event_key": None,
            }

            if self.include_shapes:
                if self.shape_max_points and shape:
                    rec["geom"] = {"shape_points": _parse_shape_points(shape, max_points=self.shape_max_points)}
                elif shape:
                    rec["raw"] = {"shape_raw": shape}

            # Drop rows that are truly empty
            if county == "Unknown" and out == 0 and served == 0 and not shape:
                continue

            records.append(rec)

        return records

    # ----------------- normalize -----------------

    def format_raw(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        xml = raw.get("xml") or {}
        outages_xml = xml.get("GetAllOutages") or ""
        counties_xml = xml.get("GetAllCounties") or ""

        total_out, total_served, outage_events = self._parse_get_all_outages(outages_xml)
        county_records = self._parse_get_all_counties(counties_xml)

        # Important: totals should come from GetAllOutages (authoritative),
        # counties are breakdown only.
        return {
            "utility": self.utility,
            "region": self.region,

            # "data" is your county breakdown records (matches your pipeline expectations)
            "data": county_records,

            "total_customers_out": total_out,
            "total_customers_served": total_served if total_served > 0 else None,

            # deterministic event count + keep snapshot in raw_snapshot
            "outage_events": len(outage_events),
            "outage_events_snapshot": outage_events,  # optional, but useful for deterministic per-event ingest

            "raw_snapshot": raw,
            "meta": {
                "source_type": "omswebmap_mobilemap",
                "data_url": self.data_url,
                "endpoints": {
                    "GetAllOutages": self._url_get_all_outages(),
                    "GetAllCounties": self._url_get_all_counties(),
                },
                "fetched_at": raw.get("fetched_at"),
                "event_count": len(outage_events),
                "county_record_count": len(county_records),
            },
        }

    def fetch_formatted(self) -> Dict[str, Any]:
        return self.format_raw(self.fetch_raw())