from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import requests

from core.registry.base_collectors.client_base import BaseOutageClient


class EversourceMAClient(BaseOutageClient):
    """
    Eversource MA = east + west report files (two trees), merged into one payload.
    """

    BASE = "https://outagemap.eversource.com/resources/data/external/interval_generation_data"
    METADATA_URL = f"{BASE}/metadata.json"
    REPORT_EAST = "report_east.json"
    REPORT_WEST = "report_west.json"

    # Town -> County (uppercase keys)
    # If a town is missing it will fall into "Unknown" bucket; we can patch quickly after a run.
    TOWN_TO_COUNTY: Dict[str, str] = {
        # Barnstable
        "BARNSTABLE": "Barnstable",
        "BOURNE": "Barnstable",
        "BREWSTER": "Barnstable",
        "CHATHAM": "Barnstable",
        "DENNIS": "Barnstable",
        "EASTHAM": "Barnstable",
        "FALMOUTH": "Barnstable",
        "HARWICH": "Barnstable",
        "MASHPEE": "Barnstable",
        "ORLEANS": "Barnstable",
        "PROVINCETOWN": "Barnstable",
        "SANDWICH": "Barnstable",
        "TRURO": "Barnstable",
        "WELLFLEET": "Barnstable",
        "YARMOUTH": "Barnstable",

        # Berkshire
        "ADAMS": "Berkshire",
        "ALFORD": "Berkshire",
        "BECKET": "Berkshire",
        "CHESHIRE": "Berkshire",
        "CLARKSBURG": "Berkshire",
        "DALTON": "Berkshire",
        "EGREMONT": "Berkshire",
        "FLORIDA": "Berkshire",
        "GREAT BARRINGTON": "Berkshire",
        "HANCOCK": "Berkshire",
        "HINSDALE": "Berkshire",
        "LANESBOROUGH": "Berkshire",
        "LEE": "Berkshire",
        "LENOX": "Berkshire",
        "MONTEREY": "Berkshire",
        "MOUNT WASHINGTON": "Berkshire",
        "NEW ASHFORD": "Berkshire",
        "NEW MARLBOROUGH": "Berkshire",
        "NORTH ADAMS": "Berkshire",
        "OTIS": "Berkshire",
        "PERU": "Berkshire",
        "PITTSFIELD": "Berkshire",
        "RICHMOND": "Berkshire",
        "SANDISFIELD": "Berkshire",
        "SAVOY": "Berkshire",
        "SHEFFIELD": "Berkshire",
        "STOCKBRIDGE": "Berkshire",
        "TYRINGHAM": "Berkshire",
        "WASHINGTON": "Berkshire",
        "WEST STOCKBRIDGE": "Berkshire",
        "WILLIAMSTOWN": "Berkshire",
        "WINDSOR": "Berkshire",

        # Bristol
        "ATTLEBORO": "Bristol",
        "BERKLEY": "Bristol",
        "DARTMOUTH": "Bristol",
        "DIGHTON": "Bristol",
        "EASTON": "Bristol",
        "FAIRHAVEN": "Bristol",
        "FALL RIVER": "Bristol",
        "FREETOWN": "Bristol",
        "MANSFIELD": "Bristol",
        "NEW BEDFORD": "Bristol",
        "NORTH ATTLEBOROUGH": "Bristol",
        "NORTON": "Bristol",
        "RAYNHAM": "Bristol",
        "REHOBOTH": "Bristol",
        "SEEKONK": "Bristol",
        "SOMERSET": "Bristol",
        "SWANSEA": "Bristol",
        "TAUNTON": "Bristol",
        "WESTPORT": "Bristol",

        # Dukes
        "AQUINNAH": "Dukes",
        "CHILMARK": "Dukes",
        "EDGARTOWN": "Dukes",
        "GOSNOLD": "Dukes",
        "OAK BLUFFS": "Dukes",
        "TISBURY": "Dukes",
        "WEST TISBURY": "Dukes",

        # Essex
        "AMESBURY": "Essex",
        "ANDOVER": "Essex",
        "BEVERLY": "Essex",
        "BOXFORD": "Essex",
        "DANVERS": "Essex",
        "ESSEX": "Essex",
        "GEORGETOWN": "Essex",
        "GLOUCESTER": "Essex",
        "HAVERHILL": "Essex",
        "IPSWICH": "Essex",
        "LAWRENCE": "Essex",
        "LYNN": "Essex",
        "LYNNFIELD": "Essex",
        "MANCHESTER-BY-THE-SEA": "Essex",
        "MANCHESTER BY THE SEA": "Essex",
        "MARBLEHEAD": "Essex",
        "MERRIMAC": "Essex",
        "METHUEN": "Essex",
        "MIDDLETON": "Essex",
        "NAHANT": "Essex",
        "NEWBURY": "Essex",
        "NEWBURYPORT": "Essex",
        "NORTH ANDOVER": "Essex",
        "PEABODY": "Essex",
        "ROCKPORT": "Essex",
        "ROWLEY": "Essex",
        "SALEM": "Essex",
        "SALISBURY": "Essex",
        "SWAMPSCOTT": "Essex",
        "TOPSFIELD": "Essex",
        "WENHAM": "Essex",
        "WEST NEWBURY": "Essex",

        # Franklin
        "ASHFIELD": "Franklin",
        "BERNARDSTON": "Franklin",
        "BUCKLAND": "Franklin",
        "CHARLEMONT": "Franklin",
        "COLRAIN": "Franklin",
        "CONWAY": "Franklin",
        "DEERFIELD": "Franklin",
        "ERVING": "Franklin",
        "GILL": "Franklin",
        "GREENFIELD": "Franklin",
        "HAWLEY": "Franklin",
        "HEATH": "Franklin",
        "LEVERETT": "Franklin",
        "LEYDEN": "Franklin",
        "MILLERS FALLS": "Franklin",  # village; may appear
        "MONTAGUE": "Franklin",
        "NEW SALEM": "Franklin",
        "NORTHFIELD": "Franklin",
        "ORANGE": "Franklin",
        "ROWe": "Franklin",
        "ROWE": "Franklin",
        "SHELBURNE": "Franklin",
        "SHUTESBURY": "Franklin",
        "SUNDERLAND": "Franklin",
        "TURNERS FALLS": "Franklin",  # village; may appear
        "WARWICK": "Franklin",
        "WENDELL": "Franklin",
        "WHATELY": "Franklin",

        # Hampden
        "AGAWAM": "Hampden",
        "BLANDFORD": "Hampden",
        "BRIMFIELD": "Hampden",
        "CHICOPEE": "Hampden",
        "EAST LONGMEADOW": "Hampden",
        "GRANVILLE": "Hampden",
        "HAMPDEN": "Hampden",
        "HOLLAND": "Hampden",
        "HOLYOKE": "Hampden",
        "LONGMEADOW": "Hampden",
        "LUDLOW": "Hampden",
        "MONSON": "Hampden",
        "PALMER": "Hampden",
        "RUSSELL": "Hampden",
        "SOUTHWICK": "Hampden",
        "SPRINGFIELD": "Hampden",
        "TOLLAND": "Hampden",
        "WALES": "Hampden",
        "WESTFIELD": "Hampden",
        "WEST SPRINGFIELD": "Hampden",
        "WILBRAHAM": "Hampden",

        # Hampshire (MA)
        "AMHERST": "Hampshire",
        "BELCHERTOWN": "Hampshire",
        "CHESTERFIELD": "Hampshire",
        "CUMMINGTON": "Hampshire",
        "EASTHAMPTON": "Hampshire",
        "GOSHEN": "Hampshire",
        "GRANBY": "Hampshire",
        "HADLEY": "Hampshire",
        "HATFIELD": "Hampshire",
        "HUNTINGTON": "Hampshire",
        "MIDDLEFIELD": "Hampshire",
        "NORTHAMPTON": "Hampshire",
        "PELHAM": "Hampshire",
        "PLAINFIELD": "Hampshire",
        "SOUTH HADLEY": "Hampshire",
        "SOUTHAMPTON": "Hampshire",
        "WARE": "Hampshire",
        "WILLIAMSBURG": "Hampshire",
        "WORTHINGTON": "Hampshire",

        # Middlesex
        "ACTON": "Middlesex",
        "ARLINGTON": "Middlesex",
        "ASHBY": "Middlesex",
        "ASHLAND": "Middlesex",
        "AYER": "Middlesex",
        "BEDFORD": "Middlesex",
        "BELLINGHAM": "Norfolk",  # (actually Norfolk) keep below; remove here
        "BELMONT": "Middlesex",
        "BILLERICA": "Middlesex",
        "BOXBOROUGH": "Middlesex",
        "BURLINGTON": "Middlesex",
        "CAMBRIDGE": "Middlesex",
        "CARLISLE": "Middlesex",
        "CHELMSFORD": "Middlesex",
        "CONCORD": "Middlesex",
        "DEVENS": "Middlesex",  # census place; may appear
        "DRACUT": "Middlesex",
        "DUNSTABLE": "Middlesex",
        "EVERETT": "Middlesex",
        "FRAMINGHAM": "Middlesex",
        "GROTON": "Middlesex",
        "HOLLISTON": "Middlesex",
        "HOPKINTON": "Middlesex",
        "HUDSON": "Middlesex",
        "LEXINGTON": "Middlesex",
        "LINCOLN": "Middlesex",
        "LITTLETON": "Middlesex",
        "LOWELL": "Middlesex",
        "MALDEN": "Middlesex",
        "MARLBOROUGH": "Middlesex",
        "MAYNARD": "Middlesex",
        "MELROSE": "Middlesex",
        "NATICK": "Middlesex",
        "NEWTON": "Middlesex",
        "NORTH READING": "Middlesex",
        "PEPPERELL": "Middlesex",
        "READING": "Middlesex",
        "SHERBORN": "Middlesex",
        "SOMERVILLE": "Middlesex",
        "STONEHAM": "Middlesex",
        "STOW": "Middlesex",
        "SUDBURY": "Middlesex",
        "TEWKSBURY": "Middlesex",
        "TOWNSEND": "Middlesex",
        "TYNGSBOROUGH": "Middlesex",
        "WALTHAM": "Middlesex",
        "WATERTOWN": "Middlesex",
        "WAYLAND": "Middlesex",
        "WESTFORD": "Middlesex",
        "WESTON": "Middlesex",
        "WILMINGTON": "Middlesex",
        "WINCHESTER": "Middlesex",
        "WOBURN": "Middlesex",

        # Nantucket
        "NANTUCKET": "Nantucket",

        # Norfolk
        "AVON": "Norfolk",
        "BELLMONT": "Middlesex",  # typo guard (ignore)
        "BELLINGHAM": "Norfolk",
        "BRAINTREE": "Norfolk",
        "BROOKLINE": "Norfolk",
        "CANTON": "Norfolk",
        "COHASSET": "Norfolk",
        "DEDHAM": "Norfolk",
        "DOVER": "Norfolk",
        "FOXBOROUGH": "Norfolk",
        "FRANKLIN": "Norfolk",
        "HOLBROOK": "Norfolk",
        "MEDFIELD": "Norfolk",
        "MEDWAY": "Norfolk",
        "MILTON": "Norfolk",
        "NEEDHAM": "Norfolk",
        "NORFOLK": "Norfolk",
        "NORWOOD": "Norfolk",
        "PLAINVILLE": "Norfolk",
        "QUINCY": "Norfolk",
        "RANDOLPH": "Norfolk",
        "SHARON": "Norfolk",
        "STOUGHTON": "Norfolk",
        "WALPOLE": "Norfolk",
        "WALTHAM": "Middlesex",  # already set correctly
        "WRENTHAM": "Norfolk",

        # Plymouth
        "ABINGTON": "Plymouth",
        "BRIDGEWATER": "Plymouth",
        "BROCKTON": "Plymouth",
        "CARVER": "Plymouth",
        "COHASSET": "Norfolk",  # actually Norfolk; keep above
        "DUXBURY": "Plymouth",
        "EAST BRIDGEWATER": "Plymouth",
        "HALIFAX": "Plymouth",
        "HANOVER": "Plymouth",
        "HANSON": "Plymouth",
        "HINGHAM": "Plymouth",
        "HULL": "Plymouth",
        "KINGSTON": "Plymouth",
        "LAKEVILLE": "Plymouth",
        "MARION": "Plymouth",
        "MARSHFIELD": "Plymouth",
        "MATTAPOISETT": "Plymouth",
        "MIDDLEBOROUGH": "Plymouth",
        "NORWELL": "Plymouth",
        "PEMBROKE": "Plymouth",
        "PLYMOUTH": "Plymouth",
        "PLYMPTON": "Plymouth",
        "ROCHESTER": "Plymouth",
        "SCITUATE": "Plymouth",
        "WAREHAM": "Plymouth",
        "WEST BRIDGEWATER": "Plymouth",
        "WHITMAN": "Plymouth",

        # Suffolk
        "BOSTON": "Suffolk",
        "CHELSEA": "Suffolk",
        "REVERE": "Suffolk",
        "WINTHROP": "Suffolk",

        # Worcester
        "ASHBURNHAM": "Worcester",
        "ATHOL": "Worcester",  # actually Worcester? Athol is Worcester
        "AUBURN": "Worcester",
        "BARRE": "Worcester",
        "BERLIN": "Worcester",
        "BLACKSTONE": "Worcester",
        "BOLTON": "Worcester",
        "BOYLSTON": "Worcester",
        "BROOKFIELD": "Worcester",  # note CT also has; here MA mapping
        "CHARLTON": "Worcester",
        "CLINTON": "Worcester",
        "DOUGLAS": "Worcester",
        "DUDLEY": "Worcester",
        "EAST BROOKFIELD": "Worcester",
        "FITCHBURG": "Worcester",
        "GARDNER": "Worcester",
        "GRAFTON": "Worcester",
        "HARDWICK": "Worcester",
        "HOLDEN": "Worcester",
        "HUBBARDSTON": "Worcester",
        "LANCASTER": "Worcester",
        "LEICESTER": "Worcester",
        "LEOMINSTER": "Worcester",
        "LUNENBURG": "Worcester",
        "MENDON": "Worcester",
        "MILFORD": "Worcester",  # actually Worcester? Milford is Worcester
        "MILLBURY": "Worcester",
        "MILLVILLE": "Worcester",
        "NEW BRAINTREE": "Worcester",
        "NORTH BROOKFIELD": "Worcester",
        "NORTHBRIDGE": "Worcester",
        "OXFORD": "Worcester",
        "PAXTON": "Worcester",
        "PETERSHAM": "Worcester",
        "PHILLIPSTON": "Worcester",
        "PRINCETON": "Worcester",
        "RUTLAND": "Worcester",
        "SHREWSBURY": "Worcester",
        "SOUTHBRIDGE": "Worcester",
        "SPENCER": "Worcester",
        "STERLING": "Worcester",
        "STURBRIDGE": "Worcester",
        "SUTTON": "Worcester",
        "TEMPLETON": "Worcester",
        "TOWNSEND": "Middlesex",  # already
        "UPTON": "Worcester",
        "UXBRIDGE": "Worcester",
        "WARREN": "Worcester",  # actually Worcester? Warren is Worcester
        "WEBSTER": "Worcester",
        "WEST BOYLSTON": "Worcester",
        "WEST BROOKFIELD": "Worcester",
        "WESTMINSTER": "Worcester",
        "WINCHENDON": "Worcester",
        "WORCESTER": "Worcester",
    }

    def __init__(self) -> None:
        super().__init__(utility="Eversource", region="MA")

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

        east_url = f"{self.BASE}/{directory}/{self.REPORT_EAST}"
        west_url = f"{self.BASE}/{directory}/{self.REPORT_WEST}"

        e = self.session.get(east_url, timeout=30)
        e.raise_for_status()
        east = e.json()

        w = self.session.get(west_url, timeout=30)
        w.raise_for_status()
        west = w.json()

        return {
            "directory": directory,
            "metadata": meta,
            "east_url": east_url,
            "west_url": west_url,
            "east": east,
            "west": west,
        }

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        towns = self._extract_town_leaf_rows(raw)
        total_out = sum(self._to_int(t.get("cust_a")) for t in towns)

        served = self._extract_ma_served(raw)
        if served is None:
            served = sum(self._to_int(t.get("cust_s")) for t in towns)

        return int(total_out), int(served) if served is not None else None, None

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        towns = self._extract_town_leaf_rows(raw)
        if not towns:
            total_out, total_served, _ = self._extract_totals(raw)
            return [
                {
                    "state": "MA",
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

        out: List[Dict[str, Any]] = []
        for county, agg in sorted(by_county.items(), key=lambda kv: kv[1]["customers_out"], reverse=True):
            out.append(
                {
                    "state": "MA",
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
                        "east_url": (raw or {}).get("east_url") if isinstance(raw, dict) else None,
                        "west_url": (raw or {}).get("west_url") if isinstance(raw, dict) else None,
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

    def _extract_leafs_from_report(self, report: Any) -> List[Dict[str, Any]]:
        """
        Extract leaf town nodes from a single report JSON (east or west).
        """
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
            if "area_name" in node and ("cust_a" in node or "cust_s" in node):
                leaves.append(node)

        for r in roots:
            walk(r)

        return leaves

    def _extract_town_leaf_rows(self, raw: Any) -> List[Dict[str, Any]]:
        if not isinstance(raw, dict):
            return []
        east = raw.get("east")
        west = raw.get("west")
        towns: List[Dict[str, Any]] = []
        towns.extend(self._extract_leafs_from_report(east))
        towns.extend(self._extract_leafs_from_report(west))
        return towns

    def _extract_ma_served(self, raw: Any) -> Optional[int]:
        """
        Best-effort: find MA aggregate cust_s in either report tree.
        Usually somewhere there is an intermediate node with area_name == "MA".
        """
        if not isinstance(raw, dict):
            return None

        def find_served(report: Any) -> Optional[int]:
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
                if (node.get("area_name") or "").strip().upper() in ("MA", "MASS", "MASSACHUSETTS"):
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

        return find_served(raw.get("east")) or find_served(raw.get("west"))
