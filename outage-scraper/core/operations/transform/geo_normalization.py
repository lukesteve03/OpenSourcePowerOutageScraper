from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
import os

try:
    import requests
    import geopandas as gpd
except Exception:  # pragma: no cover
    requests = None
    gpd = None


REPO_ROOT = Path(__file__).resolve().parents[3]  # /app


# -----------------------------
# Normalization constants
# -----------------------------

# Direction abbreviations -> full words (supports dotted variants too)
DIR_WORDS: Dict[str, str] = {
    "N": "NORTH",
    "N.": "NORTH",
    "S": "SOUTH",
    "S.": "SOUTH",
    "E": "EAST",
    "E.": "EAST",
    "W": "WEST",
    "W.": "WEST",
    "NE": "NORTHEAST",
    "NW": "NORTHWEST",
    "SE": "SOUTHEAST",
    "SW": "SOUTHWEST",
}

# Common abbreviations
ABBREV_WORDS: Dict[str, str] = {
    "ST": "SAINT",
    "ST.": "SAINT",
}

# Full state names -> USPS codes
STATE_NAME_TO_CODE: Dict[str, str] = {
    "ALABAMA": "AL",
    "ALASKA": "AK",
    "ARIZONA": "AZ",
    "ARKANSAS": "AR",
    "CALIFORNIA": "CA",
    "COLORADO": "CO",
    "CONNECTICUT": "CT",
    "DELAWARE": "DE",
    "FLORIDA": "FL",
    "GEORGIA": "GA",
    "HAWAII": "HI",
    "IDAHO": "ID",
    "ILLINOIS": "IL",
    "INDIANA": "IN",
    "IOWA": "IA",
    "KANSAS": "KS",
    "KENTUCKY": "KY",
    "LOUISIANA": "LA",
    "MAINE": "ME",
    "MARYLAND": "MD",
    "MASSACHUSETTS": "MA",
    "MICHIGAN": "MI",
    "MINNESOTA": "MN",
    "MISSISSIPPI": "MS",
    "MISSOURI": "MO",
    "MONTANA": "MT",
    "NEBRASKA": "NE",
    "NEVADA": "NV",
    "NEW HAMPSHIRE": "NH",
    "NEW JERSEY": "NJ",
    "NEW MEXICO": "NM",
    "NEW YORK": "NY",
    "NORTH CAROLINA": "NC",
    "NORTH DAKOTA": "ND",
    "OHIO": "OH",
    "OKLAHOMA": "OK",
    "OREGON": "OR",
    "PENNSYLVANIA": "PA",
    "RHODE ISLAND": "RI",
    "SOUTH CAROLINA": "SC",
    "SOUTH DAKOTA": "SD",
    "TENNESSEE": "TN",
    "TEXAS": "TX",
    "UTAH": "UT",
    "VERMONT": "VT",
    "VIRGINIA": "VA",
    "WASHINGTON": "WA",
    "WEST VIRGINIA": "WV",
    "WISCONSIN": "WI",
    "WYOMING": "WY",
    "DISTRICT OF COLUMBIA": "DC",
    "WASHINGTON DC": "DC",
    "WASHINGTON D.C.": "DC",
}


# Add CO suffix handling + common "bucket" labels that are not geographic
COUNTY_SUFFIXES_TO_STRIP = (
    " COUNTY",
    " PARISH",
    " BOROUGH",
    " CENSUS AREA",
    " MUNICIPALITY",
    " CITY AND BOROUGH",
    " CITY AND COUNTY",
    " CO",
    " CO.",
)

NON_GEO_KEYS = {
    "OTHER",
    "EVENT",
    "SYSTEM TOTAL",
    "GENERAL OFFICE",
    "AREA",
}

# "(ST)" at end, or "_ST" at end
_STATE_PAREN_RE = re.compile(r"^\s*(.+?)\s*\(\s*([A-Z]{2})\s*\)\s*$")
_STATE_UNDERSCORE_RE = re.compile(r"^\s*(.+?)\s*[_\s]([A-Z]{2})\s*$")

_WS_RE = re.compile(r"\s+")
PLSS_TR_RE = re.compile(r"(?i)^T(\d+)([NS])R(\d+)([EW])$")

# BLM PLSS Township layer query endpoint (layer 1)
BLM_TOWNSHIP_QUERY = (
    "https://gis.blm.gov/arcgis/rest/services/Cadastral/BLM_Natl_PLSS_CadNSDI/MapServer/1/query"
)

# Minimal state FIPS map (add more if you extend this beyond CO)
STATE_CODE_TO_FIPS: Dict[str, str] = {
    "CO": "08",
}
PLSS_JSON_CACHE_PATH = Path("config/metadata/plss_cache.json")

def _cache_dir() -> Path:
    # put cache under your data dir if you want; default: local .cache_plss
    p = Path(os.environ.get("PLSS_CACHE_DIR", ".cache_plss"))
    p.mkdir(parents=True, exist_ok=True)
    return p

ZIP_PAREN_RE = re.compile(r"^\s*(\d{5})(?:-\d{4})?\s*\(([^)]+)\)\s*$")
ZIP_PREFIX_RE = re.compile(r"^\s*(\d{5})(?:-\d{4})?\s+(.+?)\s*$")
PAREN_ZIP_RE = re.compile(r"^\s*([^(]+?)\s*\((\d{5})(?:-\d{4})?\)\s*$")

_LOCALITY_SPLIT_RE = re.compile(r"\s*[;,/|]\s*")

class GeoNormalizer:
    """
    Loads SimpleMaps indexes and normalizes area labels to canonical counties.

    Key concepts:
      - normalize_state_code(): returns 2-letter USPS code when possible
      - normalize_county_key(): returns an uppercase normalized county key (no suffix)
      - resolve_county_for_state(): tries county -> city -> neighborhood -> ZIP -> title-case fallback
    """

    def __init__(self) -> None:
        self.uscounties_index: Dict[Tuple[str, str], str] = self._load_uscounties_index()
        self.uscities_index: Dict[Tuple[str, str], str] = self._load_uscities_index()
        self.usneighborhoods_index: Dict[Tuple[str, str], str] = self._load_usneighborhoods_index()
        self.uszips_index: Dict[Tuple[str, str], str] = self._load_uszips_index()
        # VT towns -> county fallback (for Vermont where "town" is commonly used)
        self.vt_towns_index: Dict[str, str] = self._load_vt_towns_index()
        self.ny_towns_index: Dict[str, str] = self._load_ny_towns_index()
        self._plss_cache_path = PLSS_JSON_CACHE_PATH
        self._plss_cache: Dict[str, str] = self._load_plss_cache(self._plss_cache_path)
        self._plss_cache_dirty: bool = False

    # -----------------------------
    # Public helpers
    # -----------------------------

    @staticmethod
    def normalize_state_code(v: Any) -> Optional[str]:
        """
        Accepts:
          - "CA"
          - "California"
          - "STATE OF CALIFORNIA"
          - "CA-XX" / "CA_XX" / "CA.XX" (will normalize separators and try again)
        """
        if v is None:
            return None

        s = str(v).strip()
        if not s:
            return None

        s = s.replace(".", " ").replace("_", " ").replace("-", " ")
        s = " ".join(s.split())
        up = s.upper()

        if len(up) == 2 and up.isalpha():
            return up

        if up.startswith("STATE OF "):
            up = up[len("STATE OF ") :].strip()

        return STATE_NAME_TO_CODE.get(up)

    @staticmethod
    def is_multi_region(region: Any) -> bool:
        if not region:
            return False
        return "_" in str(region)

    @staticmethod
    def normalize_county_key(name: Any) -> str:
        """
        Canonical county normalizer (single implementation).

        Output:
          - UPPERCASE
          - whitespace-collapsed
          - direction abbreviations expanded (N/W/etc)
          - ST/ST. expanded to SAINT
          - common admin suffixes stripped (COUNTY/PARISH/...)
        """
        s = "" if name is None else str(name)
        s = s.strip()
        if not s:
            return ""

        s = s.replace("-", " ")
        s = _WS_RE.sub(" ", s).strip()

        # Keep dotted abbreviations as tokens (e.g. "N.")
        parts = [p for p in s.split(" ") if p]
        out_parts: list[str] = []
        for p in parts:
            up = p.upper()

            # Normalize tokens like "N." (already handled in DIR_WORDS)
            if up in DIR_WORDS:
                up = DIR_WORDS[up]
            if up in ABBREV_WORDS:
                up = ABBREV_WORDS[up]

            out_parts.append(up)

        up = " ".join(out_parts).strip()

        for suf in COUNTY_SUFFIXES_TO_STRIP:
            if up.endswith(suf):
                up = up[: -len(suf)].strip()
                break

        return up
    def _extract_embedded_state(self, area_raw: Any) -> Tuple[Optional[str], Any]:
        """
        Handles things like:
          - 'LINCOLN(WY)' -> ('WY', 'LINCOLN')
          - 'TETON(ID)'   -> ('ID', 'TETON')
          - 'LINCOLN_SD'  -> ('SD', 'LINCOLN')
        Returns (state_code, cleaned_area_raw). state_code may be None.
        """
        if area_raw is None:
            return None, area_raw
        s = str(area_raw).strip()
        if not s:
            return None, area_raw

        m = _STATE_PAREN_RE.match(s.upper())
        if m:
            return m.group(2), m.group(1).strip()

        m = _STATE_UNDERSCORE_RE.match(s.upper())
        if m and m.group(2) in STATE_NAME_TO_CODE.values():
            return m.group(2), m.group(1).strip()

        return None, area_raw

    def _county_lookup_with_spacejoin(self, state_code: str, key: str) -> Optional[str]:
        """
        Tries county lookup with:
          - normal key (e.g. 'DU PAGE')
          - space-joined key (e.g. 'DUPAGE')
        Useful for counties like 'DuPage' that sometimes appear as 'DU PAGE'.
        """
        hit = self.uscounties_index.get((state_code, key))
        if hit:
            return hit
        joined = key.replace(" ", "")
        if joined != key:
            return self.uscounties_index.get((state_code, joined))
        return None

    def _resolve_county_for_state_with_hit(self, state_code: str, area_raw: Any) -> Tuple[str, bool]:
        s0 = "" if area_raw is None else str(area_raw).strip()
        if not s0:
            return "Unknown", False

        # embedded state hint overrides passed-in state
        embedded_state, cleaned = self._extract_embedded_state(s0)
        if embedded_state:
            state_code = embedded_state
            s0 = str(cleaned).strip()

        key0 = self.normalize_county_key(s0)
        if not key0:
            return "Unknown", False

        # non-geo buckets
        if key0 in NON_GEO_KEYS:
            return "Unknown", False

        # multi-value handling (commas/semicolons/slashes)
        cands = self._candidate_locality_keys(s0)
        if len(cands) > 1:
            hits: set[str] = set()
            for ck in cands:
                # try as county first
                canon = self._county_lookup_with_spacejoin(state_code, ck)
                if canon:
                    hits.add(canon)
                    continue
                # then as city
                city_county = self.uscities_index.get((state_code, ck))
                if city_county:
                    city_key = self.normalize_county_key(city_county)
                    hits.add(self.uscounties_index.get((state_code, city_key)) or city_county)
                    continue
                # then neighborhood
                nb_county = self.usneighborhoods_index.get((state_code, ck))
                if nb_county:
                    nb_key = self.normalize_county_key(nb_county)
                    hits.add(self.uscounties_index.get((state_code, nb_key)) or nb_county)
                    continue
                # then NY/VT fallbacks if applicable
                if state_code == "VT":
                    vt_hit = self.vt_towns_index.get(ck)
                    if vt_hit:
                        vt_key = self.normalize_county_key(vt_hit)
                        hits.add(self.uscounties_index.get(("VT", vt_key)) or vt_hit)
                if state_code == "NY":
                    ny_hit = self.ny_towns_index.get(ck)
                    if ny_hit:
                        ny_key = self.normalize_county_key(ny_hit)
                        hits.add(self.uscounties_index.get(("NY", ny_key)) or ny_hit)

            if len(hits) == 1:
                return next(iter(hits)), True
            # ambiguous multi-county list -> treat as unknown
            return "Unknown", False

        # single key from here on
        key = key0

        if not key:
            return "Unknown", False

        # ZIP (Place) etc
        zip5, place = self._extract_zip_and_place(s0)
        if zip5:
            zc = self.uszips_index.get((state_code, zip5))
            if zc:
                zc_key = self.normalize_county_key(zc)
                return (self.uscounties_index.get((state_code, zc_key)) or zc), True

        if place:
            place_key = self.normalize_county_key(place)
            city_county = self.uscities_index.get((state_code, place_key))
            if city_county:
                city_key = self.normalize_county_key(city_county)
                return (self.uscounties_index.get((state_code, city_key)) or city_county), True

        # VT towns fallback
        if state_code == "VT":
            vt_hit = self.vt_towns_index.get(key)
            if vt_hit:
                vt_key = self.normalize_county_key(vt_hit)
                return (self.uscounties_index.get(("VT", vt_key)) or vt_hit), True

        # NY towns fallback (simple version; keep your improved one if you added it)
        if state_code == "NY":
            ny_hit = self.ny_towns_index.get(key)
            if ny_hit:
                ny_key = self.normalize_county_key(ny_hit)
                return (self.uscounties_index.get(("NY", ny_key)) or ny_hit), True

        # direct county
        canon = self._county_lookup_with_spacejoin(state_code, key)
        if canon:
            return canon, True


        # city
        city_county = self.uscities_index.get((state_code, key))
        if city_county:
            city_key = self.normalize_county_key(city_county)
            return (self.uscounties_index.get((state_code, city_key)) or city_county), True

        # neighborhood
        nb_county = self.usneighborhoods_index.get((state_code, key))
        if nb_county:
            nb_key = self.normalize_county_key(nb_county)
            return (self.uscounties_index.get((state_code, nb_key)) or nb_county), True

        # plain ZIP
        if key.isdigit() and len(key) == 5:
            zc = self.uszips_index.get((state_code, key))
            if zc:
                zc_key = self.normalize_county_key(zc)
                return (self.uscounties_index.get((state_code, zc_key)) or zc), True

        # PLSS
        if self._is_plss_tr(s0):
            plss_county = self._plss_tr_to_county(state_code, s0)
            if plss_county:
                return plss_county, True

        return key.title(), False

    @staticmethod
    def _strip_trailing_locality_type(key: str) -> str:
        """
        Handle ESRI-style locality tokens:
        - 'ITHACA T' -> 'ITHACA'
        - 'LOCKPORT C' -> 'LOCKPORT'
        Only strips if it's a single trailing token (T/C/V/etc).
        """
        if not key:
            return key
        parts = key.split()
        if len(parts) >= 2 and parts[-1] in {"T", "C", "V", "CITY", "TOWN", "VILLAGE"}:
            return " ".join(parts[:-1]).strip()
        return key

    def _candidate_locality_keys(self, area_raw: Any) -> list[str]:
        """
        Produces normalized candidate keys for a locality-like input.
        Splits on ';' ',' '/' '|' and strips trailing type tokens.
        """
        if area_raw is None:
            return []
        s = str(area_raw).strip()
        if not s:
            return []

        parts = [p.strip() for p in _LOCALITY_SPLIT_RE.split(s) if p.strip()]
        out: list[str] = []
        for p in parts:
            k = self.normalize_county_key(p)
            k2 = self._strip_trailing_locality_type(k)
            if k2:
                out.append(k2)
        return out

    
    @staticmethod
    def _region_to_states(region: Any) -> list[str]:
        if not region:
            return []
        s = str(region).strip()
        if "_" not in s:
            return []
        parts = [p.strip().upper() for p in s.split("_") if p.strip()]
        # keep 2-letter tokens only
        return [p for p in parts if len(p) == 2 and p.isalpha()]
    
    def resolve_county_for_region(self, region: Any, area_raw: Any) -> str:
        """
        Attempt to resolve when state_code is unknown but region encodes candidate states.
        - Tries direct county/city/neighborhood/zip within each candidate state
        - If exactly one unique county result, return it
        - If 0 or ambiguous, return "Unknown"
        """
        states = self._region_to_states(region)
        if not states:
            return "Unknown"

        # try each candidate state
        hits: set[str] = set()
        for st in states:
            c, ok = self._resolve_county_for_state_with_hit(st, area_raw)
            if ok and c and c != "Unknown":
                hits.add(c)


        if len(hits) == 1:
            return next(iter(hits))
        return "Unknown"

    # Backward-compatible alias (your probe code uses normalize_county_name)
    @staticmethod
    def normalize_county_name(name: Any) -> str:
        return GeoNormalizer.normalize_county_key(name)
    
    @staticmethod
    def _extract_zip_and_place(area_raw: Any) -> Tuple[Optional[str], Optional[str]]:
        """
        Attempts to extract (zip5, place) from strings like:
          - "30117 (Carrollton)"
          - "30117 Carrollton"
          - "Carrollton (30117)"
        Returns (zip5, place) where either can be None.
        """
        if area_raw is None:
            return None, None
        s = str(area_raw).strip()
        if not s:
            return None, None

        m = ZIP_PAREN_RE.match(s)
        if m:
            return m.group(1), m.group(2).strip()

        m = PAREN_ZIP_RE.match(s)
        if m:
            return m.group(2), m.group(1).strip()

        m = ZIP_PREFIX_RE.match(s)
        if m:
            return m.group(1), m.group(2).strip()

        return None, None


    # -----------------------------
    # PLSS JSON cache
    # -----------------------------

    @staticmethod
    def _plss_cache_key(state_code: str, tr_key: str) -> str:
        # normalize key shape to avoid duplicates
        s = re.sub(r"[\s\-_/]+", "", str(tr_key).strip()).upper()
        return f"{state_code.upper()}|{s}"

    def _load_plss_cache(self, path: Path) -> Dict[str, str]:
        try:
            if not path.exists():
                return {}
            txt = path.read_text(encoding="utf-8").strip()
            if not txt:
                return {}
            d = json.loads(txt)
            return d if isinstance(d, dict) else {}
        except Exception:
            # if file is corrupted, fail safe (don’t crash the scraper)
            return {}

    def _save_plss_cache(self) -> None:
        if not self._plss_cache_dirty:
            return
        try:
            self._plss_cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._plss_cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._plss_cache, indent=2, sort_keys=True), encoding="utf-8")
            tmp.replace(self._plss_cache_path)  # atomic-ish on Windows
            self._plss_cache_dirty = False
        except Exception:
            # fail safe: don't crash the run
            pass

    def _plss_cache_get(self, state_code: str, tr_key: str) -> Optional[str]:
        return self._plss_cache.get(self._plss_cache_key(state_code, tr_key))

    def _plss_cache_put(self, state_code: str, tr_key: str, county: str) -> None:
        k = self._plss_cache_key(state_code, tr_key)
        # only write if changed (reduces disk churn)
        if self._plss_cache.get(k) != county:
            self._plss_cache[k] = county
            self._plss_cache_dirty = True
            self._save_plss_cache()

    # -----------------------------
    # PLSS (Township/Range) -> County
    # -----------------------------

    @staticmethod
    def _is_plss_tr(area_raw: Any) -> bool:
        if area_raw is None:
            return False
        s = str(area_raw).strip()
        if not s:
            return False
        s = re.sub(r"[\s\-_/]+", "", s)
        return bool(PLSS_TR_RE.match(s))

    @staticmethod
    def _parse_plss_tr(area_raw: Any) -> Tuple[str, str, str, str, int, int]:
        """
        "T02Nr70W" -> ("002","N","070","W", 2, 70)
        """
        s = re.sub(r"[\s\-_/]+", "", str(area_raw).strip())
        m = PLSS_TR_RE.match(s)
        if not m:
            raise ValueError(f"Not a PLSS T/R key: {area_raw!r}")

        twp_int = int(m.group(1))
        rng_int = int(m.group(3))
        twp_no3 = str(twp_int).zfill(3)
        rng_no3 = str(rng_int).zfill(3)
        twp_dir = m.group(2).upper()
        rng_dir = m.group(4).upper()
        return twp_no3, twp_dir, rng_no3, rng_dir, twp_int, rng_int

    def _plss_fetch_blm_township_gdf(
        self, state_code: str, tr_key: str, prinmercd: Optional[str] = None
    ):
        if requests is None or gpd is None:
            return None  # PLSS resolution disabled if deps missing

        twp_no3, twp_dir, rng_no3, rng_dir, twp_int, rng_int = self._parse_plss_tr(tr_key)

        where_primary = (
            f"STATEABBR='{state_code}' AND "
            f"TWNSHPNO='{twp_no3}' AND TWNSHPDIR='{twp_dir}' AND "
            f"RANGENO='{rng_no3}' AND RANGEDIR='{rng_dir}'"
        )
        if prinmercd:
            where_primary += f" AND PRINMERCD='{prinmercd}'"

        # Fallback: label match if needed
        label1 = f"T{twp_int}{twp_dir} R{rng_int}{rng_dir}"
        label2 = f"T{twp_int}{twp_dir}R{rng_int}{rng_dir}"
        where_label = (
            f"STATEABBR='{state_code}' AND "
            f"(TWNSHPLAB LIKE '%{label1}%' OR TWNSHPLAB LIKE '%{label2}%')"
        )
        if prinmercd:
            where_label += f" AND PRINMERCD='{prinmercd}'"

        def _do(where: str):
            params = {
                "where": where,
                "outFields": "*",
                "returnGeometry": "true",
                "f": "geojson",
            }
            r = requests.get(BLM_TOWNSHIP_QUERY, params=params, timeout=30)
            r.raise_for_status()
            gj = r.json()
            feats = gj.get("features") or []
            if not feats:
                return None
            return gpd.GeoDataFrame.from_features(feats, crs="EPSG:4326")

        gdf = _do(where_primary)
        if gdf is not None and not gdf.empty:
            return gdf

        gdf = _do(where_label)
        if gdf is not None and not gdf.empty:
            return gdf

        return None

    def _plss_load_tiger_counties_gdf(self, state_code: str):
        if requests is None or gpd is None:
            return None

        fips = STATE_CODE_TO_FIPS.get(state_code)
        if not fips:
            return None

        cache_dir = _cache_dir()
        zip_path = cache_dir / f"tl_2025_{fips}_county.zip"
        if not zip_path.exists():
            url = f"https://www2.census.gov/geo/tiger/TIGER2025/COUNTY/tl_2025_{fips}_county.zip"
            resp = requests.get(url, timeout=60)
            resp.raise_for_status()
            zip_path.write_bytes(resp.content)

        counties = gpd.read_file(zip_path)
        if counties.crs is None:
            counties = counties.set_crs("EPSG:4326")
        else:
            counties = counties.to_crs("EPSG:4326")
        return counties

    def _plss_tr_to_county(self, state_code: str, tr_key: str) -> Optional[str]:
        """
        Returns a county display name (canonicalized via uscounties_index when possible).
        Uses a persistent JSON cache to avoid repeated GIS work.
        """
        # 0) cache hit
        cached = self._plss_cache_get(state_code, tr_key)
        if cached:
            return cached

        if requests is None or gpd is None:
            return None

        if requests is None or gpd is None:
            return None

        townships = self._plss_fetch_blm_township_gdf(state_code, tr_key)
        if townships is None or townships.empty:
            return None

        counties = self._plss_load_tiger_counties_gdf(state_code)
        if counties is None or counties.empty:
            return None

        # union township geometry (no deprecation warning)
        township_union = townships.geometry.union_all()
        t_gdf = gpd.GeoDataFrame({"tr_key": [str(tr_key).upper()]}, geometry=[township_union], crs="EPSG:4326")

        # equal-area for proper area ranking
        ea = "EPSG:5070"
        inter = gpd.overlay(counties.to_crs(ea), t_gdf.to_crs(ea), how="intersection")
        if inter.empty:
            return None

        inter["overlap_area_m2"] = inter.geometry.area
        row = inter.sort_values("overlap_area_m2", ascending=False).iloc[0]

        tiger_name = (row.get("NAME") or "").strip()
        if not tiger_name:
            return None

        # Canonicalize using your SimpleMaps county index
        key = self.normalize_county_key(tiger_name)
        canon = self.uscounties_index.get((state_code, key))
        result = canon or tiger_name

        # write-through cache so next time is instant
        self._plss_cache_put(state_code, tr_key, result)

        return result


    # -----------------------------
    # Core resolver
    # -----------------------------

    def resolve_county_for_state(self, state_code: Optional[str], area_raw: Any, region: Any = None) -> str:
        """
        Best-effort resolver:
          1) direct county
          2) city -> county
          3) neighborhood -> county
          4) ZIP -> county
          5) fallback: Title() of normalized key
        """
        s = "" if area_raw is None else str(area_raw).strip()
        if not s:
            return "Unknown"
        embedded_state, cleaned = self._extract_embedded_state(s)
        if embedded_state:
            state_code = embedded_state
            s = str(cleaned).strip()

        key = self.normalize_county_key(s)
        if not key:
            return "Unknown"
        if key in NON_GEO_KEYS:
            return "Unknown"

       # If state isn't known, try multi-region disambiguation (e.g. "MT_WY_SD_CO")
        if not state_code:
            if region and self.is_multi_region(region):
                r = self.resolve_county_for_region(region, area_raw)
                if r != "Unknown":
                    return r
            return key.title()

                # Special-case: "ZIP (Place)" / "ZIP Place" / "Place (ZIP)"
        zip5, place = self._extract_zip_and_place(s)
        if zip5:
            zc = self.uszips_index.get((state_code, zip5))
            if zc:
                zc_key = self.normalize_county_key(zc)
                return self.uscounties_index.get((state_code, zc_key)) or zc

        if place:
            place_key = self.normalize_county_key(place)
            city_county = self.uscities_index.get((state_code, place_key))
            if city_county:
                city_key = self.normalize_county_key(city_county)
                return self.uscounties_index.get((state_code, city_key)) or city_county
            
        if state_code == "VT":
            vt_hit = self.vt_towns_index.get(key)
            if vt_hit:
                vt_key = self.normalize_county_key(vt_hit)
                return self.uscounties_index.get(("VT", vt_key)) or vt_hit
        if state_code == "NY":
            cands = self._candidate_locality_keys(area_raw)

            hits: set[str] = set()
            for ck in cands:
                ny_hit = self.ny_towns_index.get(ck)
                if ny_hit:
                    hits.add(ny_hit)

            # If multiple towns map to the same county, accept it.
            if len(hits) == 1:
                ny_hit = next(iter(hits))
                ny_key = self.normalize_county_key(ny_hit)
                return self.uscounties_index.get(("NY", ny_key)) or ny_hit
        cands = self._candidate_locality_keys(s)
        if state_code and len(cands) > 1:
            hits: set[str] = set()
            for ck in cands:
                # attempt resolve per token using existing resolver logic (quick + consistent)
                token_county = self.resolve_county_for_state(state_code, ck)
                if token_county != ck.title() and token_county != "Unknown":
                    hits.add(token_county)
            if len(hits) == 1:
                return next(iter(hits))
            return "Unknown"

        # 1) direct county match
        canon = self._county_lookup_with_spacejoin(state_code, key)

        if canon:
            return canon

        # 2) city -> county_name
        city_county = self.uscities_index.get((state_code, key))
        if city_county:
            city_key = self.normalize_county_key(city_county)
            return self.uscounties_index.get((state_code, city_key)) or city_county

        # 3) neighborhood -> county_name
        nb_county = self.usneighborhoods_index.get((state_code, key))
        if nb_county:
            nb_key = self.normalize_county_key(nb_county)
            return self.uscounties_index.get((state_code, nb_key)) or nb_county

        # 4) ZIP
        if key.isdigit() and len(key) == 5:
            zc = self.uszips_index.get((state_code, key))
            if zc:
                zc_key = self.normalize_county_key(zc)
                return self.uscounties_index.get((state_code, zc_key)) or zc
            
        # VT towns -> county fallback


        # 5) PLSS township/range (e.g., T02Nr70W) -> county (BLM PLSS + TIGER)
        if self._is_plss_tr(s):
            plss_county = self._plss_tr_to_county(state_code, s)
            if plss_county:
                return plss_county

        return key.title()
    
    def matches_area_in_state(self, state_code: Optional[str], area_raw: Any) -> bool:
        """
        Returns True only if area_raw matches *real* reference data for state_code:
          - county
          - city
          - neighborhood
          - zip
        Returns False if we'd only be able to fall back to title-casing.
        """
        if not state_code:
            return False

        s = "" if area_raw is None else str(area_raw).strip()
        if not s:
            return False

        key = self.normalize_county_key(s)
        if not key:
            return False

        # 1) direct county (including space-join fallback like "DU PAGE" -> "DUPAGE")
        if self._county_lookup_with_spacejoin(state_code, key):
            return True


        # 2) city -> county
        if (state_code, key) in self.uscities_index:
            return True

        # 3) neighborhood -> county
        if (state_code, key) in self.usneighborhoods_index:
            return True

        # 4) zip -> county
        if key.isdigit() and len(key) == 5 and (state_code, key) in self.uszips_index:
            return True

        return False

    # -----------------------------
    # Index loaders (SimpleMaps)
    # -----------------------------

    def _load_uscounties_index(self) -> Dict[Tuple[str, str], str]:
        """
        Key:   (state_id, normalized_county_key)
        Value: canonical county display name from CSV "county"
        """
        path = REPO_ROOT / "us_region_data" / "simplemaps_uscounties_basicv1.91" / "uscounties.csv"
        idx: Dict[Tuple[str, str], str] = {}
        if not path.exists():
            return idx

        with path.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                st = (row.get("state_id") or "").strip().upper()
                county = (row.get("county_ascii") or "").strip()
                if not st or not county:
                    continue

                key = self.normalize_county_key(county)
                if key:
                    idx[(st, key)] = county

                county_full = (row.get("county_full") or "").strip()
                if county_full:
                    key_full = self.normalize_county_key(county_full)
                    if key_full:
                        idx[(st, key_full)] = county

        return idx

    def _load_uscities_index(self) -> Dict[Tuple[str, str], str]:
        """
        Key:   (state_id, normalized_city_key)
        Value: county_name (display)
        """
        path = REPO_ROOT / "us_region_data" / "simplemaps_uscities_basicv1.92" / "uscities.csv"
        idx: Dict[Tuple[str, str], str] = {}
        if not path.exists():
            return idx

        with path.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                st = (row.get("state_id") or "").strip().upper()
                city = (row.get("city_ascii") or "").strip()
                county_name = (row.get("county_name") or "").strip()
                if not st or not city or not county_name:
                    continue
                key = self.normalize_county_key(city)
                if key:
                    idx[(st, key)] = county_name

        return idx

    def _load_uszips_index(self) -> Dict[Tuple[str, str], str]:
        """
        Key:   (state_id, zip5)
        Value: county_name (display)
        """
        path = REPO_ROOT / "us_region_data" / "simplemaps_uszips_basicv1.93" / "uszips.csv"
        idx: Dict[Tuple[str, str], str] = {}
        if not path.exists():
            return idx

        with path.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                st = (row.get("state_id") or "").strip().upper()
                z = (row.get("zip") or "").strip()
                if not st or not z:
                    continue

                winner = (row.get("county_name") or "").strip()
                cw = (row.get("county_weights") or "").strip()

                # If weights exist, choose highest-weight county
                if cw:
                    try:
                        d = json.loads(cw)
                        if isinstance(d, dict) and d:
                            top_fips = max(d.items(), key=lambda kv: float(kv[1]))[0]
                            fips_all = (row.get("county_fips_all") or "").strip()
                            names_all = (row.get("county_names_all") or "").strip()
                            if fips_all and names_all:
                                fips_list = fips_all.split("|")
                                name_list = names_all.split("|")
                                if len(fips_list) == len(name_list):
                                    try:
                                        i = fips_list.index(str(top_fips))
                                        winner = name_list[i].strip() or winner
                                    except ValueError:
                                        pass
                    except Exception:
                        pass

                if winner:
                    idx[(st, z)] = winner

        return idx

    def _load_usneighborhoods_index(self) -> Dict[Tuple[str, str], str]:
        """
        Key:   (state_id, normalized_neighborhood_key)
        Value: county_name (display)
        """
        path = REPO_ROOT / "us_region_data" / "simplemaps_usneighborhoods_basicv2.1" / "usneighborhoods.csv"
        idx: Dict[Tuple[str, str], str] = {}
        if not path.exists():
            return idx

        with path.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                st = (row.get("state_id") or "").strip().upper()
                nb = (row.get("neighborhood") or "").strip()
                county_name = (row.get("county_name") or "").strip()
                if not st or not nb or not county_name:
                    continue
                key = self.normalize_county_key(nb)
                if key:
                    idx[(st, key)] = county_name

        return idx
    
    def _load_vt_towns_index(self) -> Dict[str, str]:
        """
        Key:   normalized town key (same normalizer as counties/cities)
        Value: county display name (canonicalized via uscounties_index when possible)
        """
        path = REPO_ROOT / "us_region_data" / "vt_towns.json"
        idx: Dict[str, str] = {}
        if not path.exists():
            return idx

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return idx

        if not isinstance(data, list):
            return idx

        for entry in data:
            if not isinstance(entry, dict):
                continue

            county_raw = (entry.get("county") or "").strip()
            towns_raw = entry.get("towns")

            if not county_raw:
                continue

            county_key = self.normalize_county_key(county_raw)
            # Canonicalize county to match SimpleMaps if possible
            county_display = self.uscounties_index.get(("VT", county_key)) or county_raw

            towns: list[str] = []
            if isinstance(towns_raw, list):
                towns = [str(t).strip() for t in towns_raw if str(t).strip()]
            elif isinstance(towns_raw, str):
                towns = [t.strip() for t in towns_raw.split(",") if t.strip()]

            for town in towns:
                tkey = self.normalize_county_key(town)
                if tkey:
                    idx[tkey] = county_display

        return idx
    def _load_ny_towns_index(self) -> Dict[str, str]:
        """
        Key:   normalized town key (normalize_county_key)
        Value: county display name (canonicalized via uscounties_index when possible)

        Only stores *unique* town->county mappings. If a town name appears in multiple
        counties, it is treated as ambiguous and skipped.
        """
        path = REPO_ROOT / "us_region_data" / "New_York_State_Towns_Hierarchy_with_Websites_20260218.csv"
        if not path.exists():
            return {}

        town_to_counties: Dict[str, set[str]] = {}

        try:
            with path.open("r", encoding="utf-8", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    county_raw = (row.get("County Name") or "").strip()
                    town_raw = (row.get("Town Name") or "").strip()

                    if not county_raw or not town_raw:
                        continue

                    tkey = self.normalize_county_key(town_raw)
                    ckey = self.normalize_county_key(county_raw)
                    if not tkey or not ckey:
                        continue

                    town_to_counties.setdefault(tkey, set()).add(ckey)
        except Exception:
            return {}

        # Reduce to only unambiguous mappings
        idx: Dict[str, str] = {}
        for tkey, counties in town_to_counties.items():
            if len(counties) != 1:
                continue  # ambiguous -> skip
            ckey = next(iter(counties))

            # canonicalize to your SimpleMaps county display if possible
            canon = self.uscounties_index.get(("NY", ckey))
            idx[tkey] = canon or ckey.title()

        return idx
