# core/base_collectors/omswebmap_gwt_rpc_base.py
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import json
import re
import requests

from core.registry.base_collectors.client_base import BaseOutageClient
from core.operations.utils import to_int, to_int_or_none


@dataclass(frozen=True)
class GwtRpcConfig:
    rpc_url: str
    x_gwt_module_base: str
    x_gwt_permutation: str
    rpc_payload: str

    # Usually "County", but some utilities use "District", "Township", etc.
    active_region_label: str = "County"

    # If Cloudflare / similar is in front, you may need cookies.
    # Provide either a dict via cookies_dict, or a raw cookie header string via cookie_header.
    cookie_header: Optional[str] = None
    cookies_dict: Optional[Dict[str, str]] = None
    drop_region_names: Optional[List[str]] = None
    active_region_label_aliases: Optional[List[str]] = None
    timeout_s: int = 20


class BaseGwtRpcClient(BaseOutageClient):
    """
    Generic NISC OMS WebMap GWT-RPC "summary" collector.

    This targets the common NISC method:
      coop.nisc.oms.webmap.services.RpcCombinedOutageDetailsService|getCombinedOutageDetails

    It does NOT attempt full GWT deserialization.
    It extracts:
      - region list (e.g., counties) from the string table
      - (served, out_raw, idx) tuples from the numeric stream
      - aligns tuples to region list by finding the best consecutive idx run

    Output rows match your canonical area_record keys.
    """

    def __init__(
        self,
        *,
        utility_name: str,
        region: str,
        cfg: Dict[str, Any],
        verify_ssl: bool = True,
    ) -> None:
        # Must be set BEFORE super().__init__() because _build_session() uses them
        self.verify_ssl = verify_ssl
        self.extra_headers: Dict[str, str] = {}

        self.cfg = GwtRpcConfig(
            rpc_url=str(cfg["rpc_url"]).strip(),
            x_gwt_module_base=str(cfg["x_gwt_module_base"]).strip(),
            x_gwt_permutation=str(cfg["x_gwt_permutation"]).strip(),
            rpc_payload=str(cfg["rpc_payload"]).strip(),
            active_region_label=str(cfg.get("active_region_label", "County")).strip() or "County",
            cookie_header=(str(cfg["cookie_header"]).strip() if cfg.get("cookie_header") else None),
            cookies_dict=(cfg.get("cookies_dict") if isinstance(cfg.get("cookies_dict"), dict) else None),
            timeout_s=int(cfg.get("timeout_s", 20)),
            drop_region_names=(cfg.get("drop_region_names") if isinstance(cfg.get("drop_region_names"), list) else None),
            active_region_label_aliases=(cfg.get("active_region_label_aliases") if isinstance(cfg.get("active_region_label_aliases"), list) else None),
        )

        extra = cfg.get("extra_headers")
        if isinstance(extra, dict):
            for k, v in extra.items():
                if k and v is not None:
                    self.extra_headers[str(k)] = str(v)

        # Now safe to call super().__init__() which calls _build_session()
        super().__init__(utility=utility_name, region=region)

        if self.cfg.cookie_header:
            self.session.headers["Cookie"] = self.cfg.cookie_header
        if self.cfg.cookies_dict:
            self.session.cookies.update(self.cfg.cookies_dict)

    def _build_session(self) -> requests.Session:
        s = self._browser_session(verify_ssl=self.verify_ssl)
        s.headers.update({
            "Accept": "*/*",
            "Content-Type": "text/x-gwt-rpc; charset=UTF-8",
            "Origin": self._origin_from_url(self.cfg.rpc_url),
            "Referer": self._referer_from_module_base(self.cfg.x_gwt_module_base),
            "X-GWT-Module-Base": self.cfg.x_gwt_module_base,
            "X-GWT-Permutation": self.cfg.x_gwt_permutation,
        })
        s.headers.update(self.extra_headers)
        return s

    def _extract_totals(
        self, raw: Any
    ) -> Tuple[int, Optional[int], Optional[int]]:
        return (0, None, None)

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        return []

    # -----------------------------
    # fetch / normalize (public)
    # -----------------------------

    def fetch_raw(self) -> Dict[str, Any]:
        resp = self.session.post(
            self.cfg.rpc_url,
            data=self.cfg.rpc_payload.encode("utf-8"),
            timeout=self.cfg.timeout_s,
        )

        if not resp.ok:
            raise RuntimeError(
                f"OMSWebMap GWT.rpc fetch failed: {resp.status_code} {resp.reason} body={resp.text[:300]!r}"
            )

        text = resp.text.strip()
        if not text.startswith("//OK"):
            # GWT-RPC errors often come back as //EX or similar.
            raise RuntimeError(f"Unexpected GWT-RPC response prefix: {text[:60]!r}")
        raw = {
                    "source_type": "omswebmap_gwt_rpc",
                    "rpc_url": self.cfg.rpc_url,
                    "x_gwt_module_base": self.cfg.x_gwt_module_base,
                    "x_gwt_permutation": self.cfg.x_gwt_permutation,
                    "active_region_label": self.cfg.active_region_label,
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                    "gwt_text": text,
                }

        #self._dump_raw_debug(raw)

        return {
            "source_type": "omswebmap_gwt_rpc",
            "rpc_url": self.cfg.rpc_url,
            "x_gwt_module_base": self.cfg.x_gwt_module_base,
            "x_gwt_permutation": self.cfg.x_gwt_permutation,
            "active_region_label": self.cfg.active_region_label,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "gwt_text": text,
        }
    @staticmethod
    def _is_stop_label(s: str) -> bool:
        t = s.strip().lower()
        return t in {
            # common UI labels / section boundaries
            "county", "counties",
            "zip code", "zip codes", "zipcode", "zipcodes", "zip code(s)",
            "grid", "district", "feeder", "substation", "city", "township", "area",
            # some utilities add special totals buckets
            "total", "totals", "summary", "customers", "customers summary",
        }

    @staticmethod
    def _looks_like_zip(s: str) -> bool:
        return re.fullmatch(r"\d{5}(-\d{4})?", s.strip()) is not None

    @staticmethod
    def _looks_like_grid(s: str) -> bool:
        return re.fullmatch(r"\d{1,3}-\d{1,3}", s.strip()) is not None

    @staticmethod
    def _looks_like_name(s: str) -> bool:
        # "Oglethorpe", "FRANKLIN", "Cherryland" etc
        return re.search(r"[A-Za-z]", s) is not None

    @classmethod
    def _extract_direct_after_label(cls, st: List[str], li: int) -> List[str]:
        """
        Try parsing region values immediately after a label occurrence.
        Stop at java/class tags, ArrayList boundary, or next UI label boundary.
        """
        direct: List[str] = []
        for j in range(li + 1, len(st)):
            s = str(st[j]).strip()
            if not s:
                continue
            if s.startswith("java.util.ArrayList/"):
                break
            if "/" in s:  # class tags, java.lang.Integer/..., etc
                break
            if cls._is_stop_label(s):
                break
            direct.append(s)
        return cls._dedup_preserve(direct)

    @classmethod
    def _score_direct_candidate(cls, label: str, vals: List[str]) -> int:
        """
        Score how plausible 'vals' is as the region list for 'label'.
        Bigger is better.
        """
        if not vals:
            return -10**9

        want = label.strip().lower()
        n = len(vals)

        z = sum(1 for v in vals if cls._looks_like_zip(v))
        g = sum(1 for v in vals if cls._looks_like_grid(v))
        a = sum(1 for v in vals if cls._looks_like_name(v))

        # Basic plausibility by label type:
        if "zip" in want:
            primary = z
        elif "grid" in want:
            primary = g
        else:
            # default for county-ish / district-ish labels
            primary = a

        # Penalize if most values look like stop-labels (shouldn't happen, but safety)
        bad = sum(1 for v in vals if cls._is_stop_label(v))

        # Prefer lists where the majority match expected shape
        # and prefer longer lists.
        score = primary * 1000 + n * 10 - bad * 2000

        # Extra: if label is zip-ish but many are NOT zips, penalize
        if "zip" in want and z < max(3, n // 2):
            score -= 5000
        if "grid" in want and g < max(3, n // 2):
            score -= 5000
        if ("county" in want or "counties" in want) and a < max(3, n // 2):
            score -= 2000

        return score

    @classmethod
    def _pick_best_label_index(cls, st: List[str], label: str) -> int:
        """
        Find the best occurrence (index) of the *display label* in the string table.
        We match case-insensitively and choose the occurrence that yields the best
        "direct-after-label" region list.
        """
        key = label.strip().lower()
        hits = [i for i, s in enumerate(st) if str(s).strip().lower() == key]
        if not hits:
            raise RuntimeError(f"Active region label {label!r} not found in string table")

        best_i = hits[0]
        best_score = -10**9

        for li in hits:
            vals = cls._extract_direct_after_label(st, li)
            sc = cls._score_direct_candidate(label, vals)
            if sc > best_score:
                best_score = sc
                best_i = li

        return best_i
    def _dump_raw_debug(self, raw: Dict[str, Any]) -> None:
        """
        Write raw GWT response to JSON for debugging.
        Never raises.
        """
        dump_dir = "./exports/gwt_raw_responses/"
        if not dump_dir:
            return

        try:
            import os
            os.makedirs(dump_dir, exist_ok=True)

            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            safe_utility = re.sub(r"[^A-Za-z0-9_-]+", "_", self.utility)

            filename = f"{safe_utility}_{self.region}_{ts}.json"
            path = os.path.join(dump_dir, filename)

            with open(path, "w", encoding="utf-8") as f:
                json.dump(raw, f, indent=2)

        except Exception:
            # do not crash pipeline for debug dump
            pass
    @classmethod
    def _extract_regions_via_region_marker(cls, st: List[str], start_i: int, label: str) -> List[str]:
        """
        Original marker-based fallback:
          find cc.nisc...Region/... after start_i (or anywhere),
          then read plain strings until java.util.ArrayList/ or next section label.
        """
        region_tag_i = None
        for i in range(start_i, len(st)):
            if str(st[i]).startswith("cc.nisc.oms.clientandserver.v2.pojo.Region/"):
                region_tag_i = i
                break
        if region_tag_i is None:
            for i, s in enumerate(st):
                if str(s).startswith("cc.nisc.oms.clientandserver.v2.pojo.Region/"):
                    region_tag_i = i
                    break
        if region_tag_i is None:
            raise RuntimeError("Could not find any Region marker in string table")

        regions: List[str] = []
        for i in range(region_tag_i + 1, len(st)):
            s = str(st[i]).strip()
            if not s:
                continue
            if s.startswith("java.util.ArrayList/"):
                break
            if "/" in s:
                continue
            if s.strip().lower() == label.strip().lower():
                continue
            if cls._is_stop_label(s):
                break

            regions.append(s)

        return cls._dedup_preserve(regions)
    def format_raw(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        text = str(raw.get("gwt_text") or "").strip()
        regions = self._extract_regions_from_string_table(text, self.cfg.active_region_label)
        drop = set(x.strip().lower() for x in (self.cfg.drop_region_names or []))
        if drop:
            regions = [r for r in regions if r.strip().lower() not in drop]
        
        region_summary = self._extract_region_summary(text, regions)

        records: List[Dict[str, Any]] = []
        for region_name in regions:
            served, out = region_summary.get(region_name, (0, 0))
            pct: Optional[float] = None
            if served > 0:
                pct = (out / served) * 100.0

            records.append(
                {
                    "state": self.region,
                    "area_name": region_name,
                    "county_name": region_name if self.cfg.active_region_label.lower() == "county" else None,
                    "customers_out": int(out),
                    "customers_served": int(served),
                    "outage_events": None,
                    "etr": None,
                    "start_time": None,
                    "percent_customers_out": pct,
                    "source_type": "omswebmap_gwt_rpc",
                    "raw": {"region": region_name},
                }
            )

        total_out = sum(int(r.get("customers_out") or 0) for r in records)
        total_served = sum(int(r.get("customers_served") or 0) for r in records)

        return {
            "utility": self.utility,
            "region": self.region,
            "data": records,
            "total_customers_out": total_out,
            "total_customers_served": total_served if total_served > 0 else None,
            "outage_events": None,
            "raw_snapshot": raw,
            "meta": {
                "source_type": "omswebmap_gwt_rpc",
                "rpc_url": raw.get("rpc_url"),
                "active_region_label": raw.get("active_region_label"),
                "region_count": len(regions),
                "fetched_at": raw.get("fetched_at"),
            },
        }

    def fetch_formatted(self) -> Dict[str, Any]:
        return self.format_raw(self.fetch_raw())

    # -----------------------------
    # internals (parsing)
    # -----------------------------

    @staticmethod
    def _origin_from_url(url: str) -> str:
        # https://host/path -> https://host
        m = re.match(r"^(https?://[^/]+)", url.strip())
        return m.group(1) if m else ""

    @staticmethod
    def _referer_from_module_base(module_base: str) -> str:
        # module_base ends with ".../maps/" typically, referer is parent app page.
        # best-effort: drop trailing "maps/" if present.
        mb = module_base.strip()
        if mb.endswith("/maps/"):
            return mb[:-5]  # keep trailing slash
        return mb

    @staticmethod
    def _extract_string_table(gwt_text: str) -> List[str]:
        """
        Pull the final JSON array of strings at the end of:
          //OK[ ... , ["...","..."],0,7]
        """
        m = re.search(r"//OK\[.*?,(\[\".*\"\]),\s*0,\s*\d+\]\s*$", gwt_text, flags=re.S)
        if not m:
            raise RuntimeError("Could not locate GWT-RPC string table")
        try:
            arr = json.loads(m.group(1))
        except Exception as e:
            raise RuntimeError(f"Failed to JSON-decode string table: {e}")
        if not isinstance(arr, list):
            raise RuntimeError(f"String table is not a list: {type(arr)}")
        # should be list[str] but keep tolerant
        return [str(x) for x in arr]

    @classmethod
    def _extract_regions_from_string_table(cls, gwt_text: str, active_region_label: str) -> List[str]:
        st = cls._extract_string_table(gwt_text)
        label = active_region_label.strip()
        if not label:
            label = "County"

        # IMPORTANT: display label matching is case-insensitive and may occur multiple times.
        li = cls._pick_best_label_index(st, label)

        # First choice: parse directly after that best label occurrence
        direct = cls._extract_direct_after_label(st, li)
        if direct:
            # Validate direct candidate using label-driven scoring threshold
            sc = cls._score_direct_candidate(label, direct)
            # "good enough" threshold: avoids returning junk small lists
            if sc > 0:
                return direct

        # Fallback: region marker path (works for SWEPA/Jackson-style tables)
        regions = cls._extract_regions_via_region_marker(st, li, label)
        if regions:
            return regions

        raise RuntimeError(f"Failed to extract regions for label={label!r}")

    @staticmethod
    def _dedup_preserve(vals: List[str]) -> List[str]:
        seen = set()
        out: List[str] = []
        for v in vals:
            if v not in seen:
                seen.add(v)
                out.append(v)
        return out
    @staticmethod
    def _decode_out(out_raw: int) -> int:
        # Observed NISC encoding (at least in your Jackson EMC sample)
        if out_raw == -7:
            return 0
        if out_raw == -12:
            return 1
        if out_raw < 0:
            return 0
        return int(out_raw)

    @classmethod
    def _extract_region_summary(cls, gwt_text: str, regions: List[str]) -> Dict[str, Tuple[int, int]]:
        if not regions:
            return {}

        k = len(regions)

        # served, marker(9/10), out_raw, optional marker, idx, termA, 7
        pat = re.compile(r"(\d+),(9|10),(-?\d+),(?:(9|10),)?(\d+),(\d+),7")
        matches = pat.findall(gwt_text)
        if not matches:
            raise RuntimeError("No (served,marker,out_raw,idx,termA,7) tuples found in GWT text")

        # group by termA because that's what changes per utility (5 vs 8 vs 18 etc)
        by_term: Dict[int, Dict[int, Tuple[int, int]]] = {}
        for served_s, marker_s, out_raw_s, _marker2, idx_s, termA_s in matches:
            served = int(served_s)
            out_raw = int(out_raw_s)
            idx = int(idx_s)
            termA = int(termA_s)

            by_term.setdefault(termA, {})
            # last write wins for idx within this termA group
            by_term[termA][idx] = (served, out_raw)

        # pick best termA group:
        # must have at least k idxs, then choose one with tightest span for any k-window
        best = None  # (best_span, -served_sum, termA, start_pos, chosen_idxs)
        for termA, by_idx in by_term.items():
            idxs = sorted(by_idx.keys())
            if len(idxs) < k:
                continue

            # find best window inside this termA group
            best_start_pos = None
            best_span = None
            best_served_sum = None

            for i in range(0, len(idxs) - k + 1):
                window = idxs[i : i + k]
                span = window[-1] - window[0]
                served_sum = sum(by_idx[j][0] for j in window)

                if best_span is None or span < best_span:
                    best_span = span
                    best_served_sum = served_sum
                    best_start_pos = i
                elif span == best_span and best_served_sum is not None and served_sum > best_served_sum:
                    best_served_sum = served_sum
                    best_start_pos = i

            if best_start_pos is None or best_span is None or best_served_sum is None:
                continue

            chosen_idxs = idxs[best_start_pos : best_start_pos + k]
            cand = (best_span, -best_served_sum, termA, best_start_pos, chosen_idxs)

            if best is None or cand < best:
                best = cand

        if best is None:
            # helpful debug: show what termAs exist
            terms = sorted((t, len(d)) for t, d in by_term.items())
            raise RuntimeError(f"No tuple-group had enough idxs for k={k}. termA groups={terms}")

        _, _, termA, _, chosen_idxs = best
        by_idx = by_term[termA]

        summary: Dict[str, Tuple[int, int]] = {}
        for region_name, idx in zip(regions, chosen_idxs):
            served, out_raw = by_idx[idx]
            summary[region_name] = (int(served), cls._decode_out(int(out_raw)))

        return summary