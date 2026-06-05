from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


class EversourceCTClient(BaseOutageClient):
    """
    Eversource (CT) town report -> county aggregation.

    Fetches latest directory via metadata.json then:
      {dir}/report_conn.json

    The report is a nested "areas" tree; leaves are towns:
      { "cust_a": {"val": <out>}, "cust_s": <served>, "area_name": "<TOWN>", "percent_out": ... }
    """

    BASE = "https://outagemap.eversource.com/resources/data/external/interval_generation_data"
    METADATA_URL = f"{BASE}/metadata.json"
    REPORT_FILENAME = "report_conn.json"

    # Town -> County mapping (uppercase keys to match report area_name)
    # This is intentionally explicit and deterministic for stable aggregation.
    # If a town is missing, it will be grouped under "Unknown".
    TOWN_TO_COUNTY: Dict[str, str] = {
        # Fairfield County
        "BETHEL": "Fairfield",
        "BRIDGEPORT": "Fairfield",
        "BROOKFIELD": "Fairfield",
        "DANBURY": "Fairfield",
        "DARIEN": "Fairfield",
        "EASTON": "Fairfield",
        "FAIRFIELD": "Fairfield",
        "GREENWICH": "Fairfield",
        "MONROE": "Fairfield",
        "NEWTOWN": "Fairfield",
        "NEW CANAAN": "Fairfield",
        "NORWALK": "Fairfield",
        "REDDING": "Fairfield",
        "RIDGEFIELD": "Fairfield",
        "SHELTON": "Fairfield",
        "SHERMAN": "Fairfield",
        "STAMFORD": "Fairfield",
        "STRATFORD": "Fairfield",
        "TRUMBULL": "Fairfield",
        "WESTON": "Fairfield",
        "WESTPORT": "Fairfield",
        "WILTON": "Fairfield",

        # Hartford County
        "AVON": "Hartford",
        "BERLIN": "Hartford",
        "BLOOMFIELD": "Hartford",
        "BRISTOL": "Hartford",
        "BURLINGTON": "Hartford",
        "CANTON": "Hartford",
        "EAST GRANBY": "Hartford",
        "EAST HARTFORD": "Hartford",
        "EAST WINDSOR": "Hartford",
        "ENFIELD": "Hartford",
        "FARMINGTON": "Hartford",
        "GLASTONBURY": "Hartford",
        "GRANBY": "Hartford",
        "HARTFORD": "Hartford",
        "MANCHESTER": "Hartford",
        "MARLBOROUGH": "Hartford",
        "NEW BRITAIN": "Hartford",
        "NEWINGTON": "Hartford",
        "PLAINVILLE": "Hartford",
        "ROCKY HILL": "Hartford",
        "SIMSBURY": "Hartford",
        "SOUTHINGTON": "Hartford",
        "SOUTH WINDSOR": "Hartford",
        "SUFFIELD": "Hartford",
        "WEST HARTFORD": "Hartford",
        "WEST WINDSOR": "Hartford",
        "WINDSOR": "Hartford",
        "WINDSOR LOCKS": "Hartford",

        # Litchfield County
        "BARKHAMSTED": "Litchfield",
        "BETHLEHEM": "Litchfield",
        "BRIDGEWATER": "Litchfield",
        "CANAAN": "Litchfield",
        "COLEBROOK": "Litchfield",
        "CORNWALL": "Litchfield",
        "GOSHEN": "Litchfield",
        "HARWINTON": "Litchfield",
        "KENT": "Litchfield",
        "LITCHFIELD": "Litchfield",
        "MORRIS": "Litchfield",
        "NEW HARTFORD": "Litchfield",
        "NEW MILFORD": "Litchfield",
        "NORFOLK": "Litchfield",
        "NORTH CANAAN": "Litchfield",
        "PLYMOUTH": "Litchfield",
        "ROXBURY": "Litchfield",
        "SALISBURY": "Litchfield",
        "SHARON": "Litchfield",
        "THOMASTON": "Litchfield",
        "TORRINGTON": "Litchfield",
        "WARREN": "Litchfield",
        "WASHINGTON": "Litchfield",
        "WATERTOWN": "Litchfield",
        "WINCHESTER": "Litchfield",
        "WOODBURY": "Litchfield",

        # Middlesex County
        "CHESTER": "Middlesex",
        "CLINTON": "Middlesex",
        "CROMWELL": "Middlesex",
        "DEEP RIVER": "Middlesex",
        "DURHAM": "Middlesex",
        "EAST HADDAM": "Middlesex",
        "EAST HAMPTON": "Middlesex",
        "ESSEX": "Middlesex",
        "HADDAM": "Middlesex",
        "KILLINGWORTH": "Middlesex",
        "MIDDLEFIELD": "Middlesex",
        "MIDDLETOWN": "Middlesex",
        "OLD SAYBROOK": "Middlesex",
        "PORTLAND": "Middlesex",
        "WESTBROOK": "Middlesex",

        # New Haven County
        "ANSONIA": "New Haven",
        "BEACON FALLS": "New Haven",
        "BETHANY": "New Haven",
        "BRANFORD": "New Haven",
        "CHESHIRE": "New Haven",
        "DERBY": "New Haven",
        "EAST HAVEN": "New Haven",
        "GUILFORD": "New Haven",
        "HAMDEN": "New Haven",
        "MERIDEN": "New Haven",
        "MIDDLEBURY": "New Haven",
        "MILFORD": "New Haven",
        "NAUGATUCK": "New Haven",
        "NEW HAVEN": "New Haven",
        "NORTH BRANFORD": "New Haven",
        "NORTH HAVEN": "New Haven",
        "ORANGE": "New Haven",
        "OXFORD": "New Haven",
        "PROSPECT": "New Haven",
        "SEYMOUR": "New Haven",
        "SOUTHBURY": "New Haven",
        "WALLINGFORD": "New Haven",
        "WATERBURY": "New Haven",
        "WEST HAVEN": "New Haven",
        "WOLCOTT": "New Haven",
        "WOODBRIDGE": "New Haven",

        # New London County
        "BOZRAH": "New London",
        "COLCHESTER": "New London",
        "EAST LYME": "New London",
        "FRANKLIN": "New London",
        "GRISWOLD": "New London",
        "GROTON": "New London",
        "LEBANON": "New London",
        "LEDYARD": "New London",
        "LISBON": "New London",
        "LYME": "New London",
        "MONTVILLE": "New London",
        "NEW LONDON": "New London",
        "NORTH STONINGTON": "New London",
        "NORWICH": "New London",
        "OLD LYME": "New London",
        "PRESTON": "New London",
        "SALEM": "New London",
        "SPRAGUE": "New London",
        "STONINGTON": "New London",
        "VOLUNTOWN": "New London",
        "WATERFORD": "New London",

        # Tolland County
        "ANDOVER": "Tolland",
        "BOLTON": "Tolland",
        "COLUMBIA": "Tolland",
        "COVENTRY": "Tolland",
        "ELLINGTON": "Tolland",
        "HEBRON": "Tolland",
        "MANSFIELD": "Tolland",
        "SOMERS": "Tolland",
        "STAFFORD": "Tolland",
        "TOLLAND": "Tolland",
        "UNION": "Tolland",
        "VERNON": "Tolland",
        "WILLINGTON": "Tolland",

        # Windham County
        "BROOKLYN": "Windham",
        "CANTERBURY": "Windham",
        "CHAPLIN": "Windham",
        "EASTFORD": "Windham",
        "HAMPTON": "Windham",
        "KILLINGLY": "Windham",
        "PLAINFIELD": "Windham",
        "POMFRET": "Windham",
        "PUTNAM": "Windham",
        "SCOTLAND": "Windham",
        "STERLING": "Windham",
        "THOMPSON": "Windham",
        "WINDHAM": "Windham",
        "WOODSTOCK": "Windham",

        # Tolland/Windham edgecases sometimes show up as cities/census names; leave unknown if missing.
    }

    def __init__(self) -> None:
        super().__init__(utility="Eversource", region="CT")

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                "Referer": "https://outagemap.eversource.com/external/default.html",
                "X-Requested-With": "XMLHttpRequest",
            }
        )
        return s

    def fetch_raw(self) -> Any:
        m = self.session.get(self.METADATA_URL, timeout=30)
        m.raise_for_status()
        meta = m.json()

        directory = meta.get("directory") or meta.get("Directory")
        if not directory or not isinstance(directory, str):
            raise RuntimeError(f"Eversource metadata missing 'directory': keys={list(meta.keys())}")

        report_url = f"{self.BASE}/{directory}/{self.REPORT_FILENAME}"
        r = self.session.get(report_url, timeout=30)
        r.raise_for_status()
        report = r.json()

        return {
            "directory": directory,
            "metadata": meta,
            "report_url": report_url,
            "report": report,
        }

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        towns = self._extract_town_leaf_rows(raw)
        total_out = sum(self._to_int(t.get("cust_a")) for t in towns)

        # served: prefer the CT aggregate node if available; else sum towns
        served = self._extract_ct_served(raw)
        if served is None:
            served = sum(self._to_int(t.get("cust_s")) for t in towns)

        # events usually not in this report; leave None
        return int(total_out), int(served) if served is not None else None, None

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        towns = self._extract_town_leaf_rows(raw)
        if not towns:
            total_out, total_served, _ = self._extract_totals(raw)
            return [
                {
                    "state": "CT",
                    "area_name": "System Total",
                    "county_name": None,
                    "customers_out": total_out,
                    "customers_served": total_served,
                    "outage_events": None,
                    "etr": None,
                    "start_time": None,
                    "percent_customers_out": None,
                    "source_type": "vendor_summary",
                    "raw": raw,
                }
            ]

        # Aggregate towns -> counties
        by_county: Dict[str, Dict[str, Any]] = {}
        for t in towns:
            town = (t.get("area_name") or "").strip().upper()
            county = self.TOWN_TO_COUNTY.get(town, "Unknown")

            bucket = by_county.setdefault(
                county,
                {"customers_out": 0, "customers_served": 0, "towns": []},
            )
            out_val = self._to_int(t.get("cust_a"))
            served_val = self._to_int(t.get("cust_s"))

            bucket["customers_out"] += out_val
            bucket["customers_served"] += served_val
            bucket["towns"].append(
                {
                    "town": town,
                    "customers_out": out_val,
                    "customers_served": served_val,
                    "percent_out": t.get("percent_out"),
                }
            )

        # Emit county rows
        out: List[Dict[str, Any]] = []
        for county, agg in sorted(by_county.items(), key=lambda kv: kv[1]["customers_out"], reverse=True):
            out.append(
                {
                    "state": "CT",
                    "area_name": county,
                    "county_name": county,
                    "customers_out": int(agg["customers_out"]),
                    "customers_served": int(agg["customers_served"]) if agg["customers_served"] else None,
                    "outage_events": None,
                    "etr": None,
                    "start_time": None,
                    "percent_customers_out": None,
                    "source_type": "vendor_county_report",
                    "raw": {
                        "county": county,
                        "town_count": len(agg["towns"]),
                        "towns": agg["towns"],
                        "report_url": (raw or {}).get("report_url") if isinstance(raw, dict) else None,
                        "directory": (raw or {}).get("directory") if isinstance(raw, dict) else None,
                    },
                }
            )

        return out

    # ---------------- helpers ----------------

    def _to_int(self, v: Any) -> int:
        try:
            if v is None:
                return 0
            if isinstance(v, dict) and "val" in v:
                v = v.get("val")
            if isinstance(v, str):
                v = v.replace(",", "").strip()
            return int(v)
        except Exception:
            return 0

    def _extract_town_leaf_rows(self, raw: Any) -> List[Dict[str, Any]]:
        """
        Walk the nested file_data.areas tree and return leaf nodes that look like towns:
          - has area_name
          - has cust_a and cust_s
          - has percent_out
          - does NOT have further "areas" children
        """
        if not isinstance(raw, dict):
            return []

        report = raw.get("report")
        if not isinstance(report, dict):
            return []

        file_data = report.get("file_data")
        if not isinstance(file_data, dict):
            return []

        roots = file_data.get("areas")
        if not isinstance(roots, list):
            return []

        leaves: List[Dict[str, Any]] = []

        def walk(node: Any) -> None:
            if not isinstance(node, dict):
                return
            children = node.get("areas")
            if isinstance(children, list) and children:
                for ch in children:
                    walk(ch)
                return

            # leaf
            if "area_name" in node and ("cust_a" in node or "cust_s" in node):
                leaves.append(node)

        for r in roots:
            walk(r)

        return leaves

    def _extract_ct_served(self, raw: Any) -> Optional[int]:
        """
        Try to pull CT aggregate cust_s from the intermediate nodes, so we don't rely on summing towns.
        We look for the node where area_name == "CT" and return its cust_s.
        """
        if not isinstance(raw, dict):
            return None

        report = raw.get("report")
        if not isinstance(report, dict):
            return None

        file_data = report.get("file_data")
        if not isinstance(file_data, dict):
            return None

        roots = file_data.get("areas")
        if not isinstance(roots, list):
            return None

        found: Optional[int] = None

        def walk(node: Any) -> None:
            nonlocal found
            if found is not None:
                return
            if not isinstance(node, dict):
                return
            if (node.get("area_name") or "").strip().upper() == "CT":
                if node.get("cust_s") is not None:
                    found = self._to_int(node.get("cust_s"))
                    return
            children = node.get("areas")
            if isinstance(children, list):
                for ch in children:
                    walk(ch)

        for r in roots:
            walk(r)

        return found
