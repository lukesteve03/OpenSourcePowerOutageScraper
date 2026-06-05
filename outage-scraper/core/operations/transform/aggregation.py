# core/transform/aggregation.py
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from core.operations.transform.geo_normalization import GeoNormalizer
from core.operations.utils import to_int, to_int_or_none


class Aggregation:
    """
    Aggregation utilities.

    Key rules:
      - Payload-level totals are authoritative when present:
          * total_customers_out (override) is FACTUAL if > 0
          * total_customers_served (reported) is FACTUAL if > 0
      - County/area sums are diagnostics only and must never overwrite payload totals.

    Multi-state handling:
      - customers_out is attributed by row-level state/county (when available)
      - total_customers_served_reported and total_customers_out (override) are attributed using:
          * default_state when region maps cleanly to one state
          * multi_state_ratios[client_id] when configured (integer-safe split)
      - *_from_counties fields remain diagnostic only
    """

    def __init__(self, geo: GeoNormalizer):
        self.geo = geo

    # -----------------------------
    # Basic coercion
    # -----------------------------
    def _parse_multi_region_states(self, region: Any) -> List[str]:
        """
        region like 'MD_DC' or 'VA_WV_TN' -> ['MD','DC',...]
        Returns [] if not multi-region.
        """
        if not isinstance(region, str):
            return []
        if "_" not in region:
            return []
        parts = [p.strip().upper() for p in region.split("_") if p.strip()]
        # keep only likely state codes (2 letters) (DC counts)
        return [p for p in parts if len(p) == 2]

    def _infer_state_from_county(self, *, region: Any, county_raw: Any) -> Optional[str]:
        if not isinstance(county_raw, str) or not county_raw.strip():
            return None

        cr = county_raw.strip().lower()
        if "district" in cr and "columbia" in cr:
            return "DC"

        candidates = self._parse_multi_region_states(region)
        if not candidates:
            return None

        for st in candidates:
            # ✅ only accept if we have a real match in reference data for that state
            if self.geo.matches_area_in_state(st, county_raw):
                return st

        return None


    # -----------------------------
    # Basic coercion (now delegates to core.utils)
    # -----------------------------
    @staticmethod
    def _to_int(v: Any) -> int:
        return to_int(v)

    @staticmethod
    def _to_int_or_none(v: Any) -> Optional[int]:
        return to_int_or_none(v)

    # -----------------------------
    # Integer-safe ratio split
    # -----------------------------
    def _split_int_by_ratios(self, total: int, ratios: Dict[str, Any]) -> Dict[str, int]:
        """
        Split an integer 'total' across states by ratio weights.
        Uses largest-remainder method so:
          - all outputs are ints
          - sum(parts) == total exactly
        """
        if total <= 0:
            return {}

        cleaned: List[Tuple[str, float]] = []
        s = 0.0

        for st_raw, r_raw in ratios.items():
            st = self.geo.normalize_state_code(st_raw) or str(st_raw).strip().upper()
            if not st:
                continue
            try:
                r = float(r_raw)
            except Exception:
                continue
            if r <= 0:
                continue
            cleaned.append((st, r))
            s += r

        if not cleaned or s <= 0:
            return {}

        scaled: List[Tuple[str, float]] = [(st, (r / s) * total) for st, r in cleaned]
        floors: Dict[str, int] = {st: int(x // 1) for st, x in scaled}
        used = sum(floors.values())
        remainder = total - used

        fracs = sorted(((st, x - floors[st]) for st, x in scaled), key=lambda t: t[1], reverse=True)
        for i in range(remainder):
            st = fracs[i % len(fracs)][0]
            floors[st] += 1

        return floors

    # -----------------------------
    # Client summary
    # -----------------------------
    def compute_client_summary(
        self,
        snapshot: Dict[str, Any],
        *,
        include_counties: bool = True,
        max_counties: Optional[int] = 50,
    ) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        clients = snapshot.get("clients", {}) or {}

        for client_id, payload in clients.items():
            row: Dict[str, Any] = {
                "client_id": client_id,
                "backend": None,
                "utility": None,
                "region": None,
                "outage_events": None,
                "total_customers_out": None,
                "total_customers_served": None,
                "customers_served_source": None,
                "error": None,
            }

            if not isinstance(payload, dict):
                row["error"] = "payload_not_dict"
                rows.append(row)
                continue

            row["backend"] = payload.get("backend")

            if "error" in payload:
                row["error"] = payload.get("error")
                rows.append(row)
                continue

            row["utility"] = payload.get("utility")
            row["region"] = payload.get("region")
            row["outage_events"] = payload.get("outage_events")

            # AUTHORITATIVE payload totals (do not overwrite later)
            row["total_customers_out"] = payload.get("total_customers_out")
            row["total_customers_served"] = payload.get("total_customers_served")
            row["customers_served_source"] = payload.get("customers_served_source")

            if include_counties:
                data = payload.get("data")
                if isinstance(data, list) and data:
                    by_county: Dict[str, Dict[str, int]] = {}
                    total_out_from_data = 0
                    served_sum_from_data = 0
                    served_present_count = 0

                    default_state = self.geo.normalize_state_code(payload.get("region"))
                    region = payload.get("region")
                    for rec in data:
                        if not isinstance(rec, dict):
                            continue

                        rec_state = self.geo.normalize_state_code(rec.get("state"))
                        state_code = rec_state or default_state

                        county_raw = (
                            rec.get("county_name")
                            or rec.get("area_name")
                            or rec.get("County Name")
                            or "Unknown"
                        )
                        county = self.geo.resolve_county_for_state(state_code, county_raw, region)

                        out_val = rec.get("customers_out", rec.get("Customers Out"))
                        served_val = rec.get("customers_served", rec.get("Customers Served"))
                        events_val = rec.get("outage_events", rec.get("Outage Events"))

                        out_i = self._to_int(out_val)
                        served_i_opt = self._to_int_or_none(served_val)
                        served_i = served_i_opt if served_i_opt is not None else 0
                        events_i = self._to_int(events_val) if events_val is not None else 0

                        total_out_from_data += out_i

                        if served_i_opt is not None:
                            served_present_count += 1
                            served_sum_from_data += served_i

                        bucket = by_county.setdefault(
                            county,
                            {"customers_out": 0, "customers_served": 0, "outage_events": 0},
                        )
                        bucket["customers_out"] += out_i
                        if served_i_opt is not None:
                            bucket["customers_served"] += served_i
                        bucket["outage_events"] += events_i

                    items = sorted(
                        by_county.items(),
                        key=lambda kv: kv[1].get("customers_out", 0),
                        reverse=True,
                    )
                    if max_counties is not None:
                        items = items[:max_counties]

                    row["county_breakdown"] = {k: v for k, v in items}

                    # For out: payload-level override is authoritative if present (>0)
                    payload_total_out = self._to_int(payload.get("total_customers_out"))
                    if payload_total_out > 0:
                        row["total_customers_out"] = payload_total_out
                    else:
                        # fallback only
                        if total_out_from_data > 0:
                            row["total_customers_out"] = total_out_from_data

                    # diagnostics
                    row["county_out_sum"] = total_out_from_data if total_out_from_data > 0 else None
                    row["county_served_sum"] = served_sum_from_data if served_present_count > 0 else None
                    row["county_served_rows_present"] = served_present_count
                    row["county_rows_total"] = len([r for r in data if isinstance(r, dict)])

            rows.append(row)

        rows.sort(key=lambda r: (str(r.get("backend") or ""), str(r.get("client_id") or "")))
        return rows

    # -----------------------------
    # State / county totals (payload totals are authoritative)
    # -----------------------------
    def compute_state_and_county_totals(
        self,
        snapshot: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """
        Build:
        - state_totals: per-state aggregates + diagnostics
        - county_totals: per-state per-county aggregates (diagnostic)

        Rules:
        - Payload totals are authoritative when present:
            * total_customers_out -> goes into state_totals[st]["total_customers_out"]
            * total_customers_served -> goes into state_totals[st]["total_customers_served_reported"]
        - Row-level sums are diagnostics only:
            * customers_out rows -> total_customers_out_from_counties
            * customers_served rows -> total_customers_served_from_counties (only when trusted)
        - For multi-region (e.g. "IA_SD_IL"), ensure all region states exist even if they have 0 outages.
        - For payload totals on multi-region clients, split via configured ratios (integer-safe).
            If ratios are missing and region is multi-state, payload totals are NOT attributed.
        """
        state_totals: Dict[str, Dict[str, Any]] = {}
        county_totals: Dict[str, Dict[str, Dict[str, int]]] = {}
        clients = snapshot.get("clients", {}) or {}

        # snapshot["multi_state_ratios"] = {"by_client": {cid: {ST: ratio}}}
        msr = snapshot.get("multi_state_ratios") or {}

        multi_state_ratios: Dict[str, Dict[str, Any]] = {}

        if isinstance(msr, dict):
            # Preferred shape:
            # {"path": "...", "count": N, "by_client": {"cid": {"IA": 0.3, ...}}}
            by_client = msr.get("by_client")
            if isinstance(by_client, dict):
                for cid, ratios in by_client.items():
                    if isinstance(cid, str) and isinstance(ratios, dict):
                        multi_state_ratios[cid] = ratios

            # Back-compat shape:
            # {"cid": {"IA": 0.3, ...}, ...}
            else:
                # If it "looks like" a direct mapping, accept it
                for cid, ratios in msr.items():
                    if cid in ("path", "count"):
                        continue
                    if isinstance(cid, str) and isinstance(ratios, dict):
                        multi_state_ratios[cid] = ratios


        def ensure_state(st: str) -> Dict[str, Any]:
            return state_totals.setdefault(
                st,
                {
                    # AUTHORITATIVE totals from payload overrides
                    "total_customers_out": 0,
                    "total_customers_served_reported": 0,
                    # DIAGNOSTIC totals from rows
                    "total_customers_out_from_counties": 0,
                    "total_customers_served_from_counties": 0,
                    # diagnostics
                    "out_discrepancy": 0,
                    "served_discrepancy": 0,
                    "county_served_rows_present": 0,
                    "county_rows_total": 0,
                    "county_served_completeness_percent": 0.0,
                },
            )

        def ensure_region_states(region: Any) -> None:
            for st in self._parse_multi_region_states(region):
                ensure_state(st)

        def _apply_payload_total(
            *,
            client_id: str,
            total: int,
            ratios: Optional[Dict[str, Any]],
            default_state: Optional[str],
            field: str,
        ) -> None:
            """
            Add an authoritative payload-level total into state_totals[field] by:
            - configured ratios if present
            - else default_state if single-state
            - else do nothing (multi-state with no ratios)
            """
            if total <= 0:
                return

            if isinstance(ratios, dict) and ratios:
                parts = self._split_int_by_ratios(total, ratios)
                if parts:
                    for st, amt in parts.items():
                        ensure_state(st)[field] += amt
                    return

            if default_state:
                ensure_state(default_state)[field] += total

        # 1) Process each client
        for client_id, payload in clients.items():
            if not isinstance(payload, dict) or payload.get("error"):
                continue

            data = payload.get("data")
            region = payload.get("region")
            default_state = self.geo.normalize_state_code(region)
            ratios = multi_state_ratios.get(client_id)

            # ✅ Always create buckets for all region states (so 0-out states appear)
            ensure_region_states(region)

            # ✅ Always attribute payload totals when possible (ratios or single-state)
            _apply_payload_total(
                client_id=client_id,
                total=self._to_int(payload.get("total_customers_served")),
                ratios=ratios,
                default_state=default_state,
                field="total_customers_served_reported",
            )
            _apply_payload_total(
                client_id=client_id,
                total=self._to_int(payload.get("total_customers_out")),
                ratios=ratios,
                default_state=default_state,
                field="total_customers_out",
            )

            # Row-level diagnostics
            if not isinstance(data, list) or not data:
                continue

            backend = payload.get("backend")
            trust_row_served = backend not in ("kubra", "kubra_v2")

            for rec in data:
                if not isinstance(rec, dict):
                    continue

                county_raw = (
                    rec.get("county_name")
                    or rec.get("area_name")
                    or rec.get("County Name")
                    or "Unknown"
                )

                rec_state = self.geo.normalize_state_code(rec.get("state"))
                state_code = rec_state or default_state

                if not state_code:
                    state_code = self._infer_state_from_county(region=region, county_raw=county_raw)
                if not state_code:
                    continue

                st_bucket = ensure_state(state_code)
                st_bucket["county_rows_total"] += 1

                out_i = self._to_int(rec.get("customers_out", rec.get("Customers Out")))
                st_bucket["total_customers_out_from_counties"] += out_i

                county_name = self.geo.resolve_county_for_state(state_code, county_raw, region)
                if county_name:
                    c_bucket = county_totals.setdefault(state_code, {}).setdefault(
                        county_name,
                        {"total_customers_out": 0, "total_customers_served_from_counties": 0},
                    )
                    c_bucket["total_customers_out"] += out_i

                served_val = rec.get("customers_served", rec.get("Customers Served"))
                if trust_row_served and served_val is not None:
                    served_i = self._to_int(served_val)
                    st_bucket["county_served_rows_present"] += 1
                    st_bucket["total_customers_served_from_counties"] += served_i
                    if county_name:
                        c_bucket["total_customers_served_from_counties"] += served_i

        # 2) Finalize diagnostics
        for st, b in state_totals.items():
            b["served_discrepancy"] = int(b["total_customers_served_reported"]) - int(
                b["total_customers_served_from_counties"]
            )
            b["out_discrepancy"] = int(b["total_customers_out"]) - int(
                b["total_customers_out_from_counties"]
            )

            denom = int(b["county_rows_total"] or 0)
            if denom > 0:
                b["county_served_completeness_percent"] = round(
                    (int(b["county_served_rows_present"]) / denom) * 100.0,
                    2,
                )
            else:
                b["county_served_completeness_percent"] = 0.0

        return state_totals, county_totals
