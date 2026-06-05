from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Callable

from core.operations.transform.aggregation import Aggregation
from core.operations.transform.geo_normalization import GeoNormalizer
from core.registry.runner_registry import RunnerConfig, RunnerRegistry, VALID_BACKENDS
from core.operations.utils import to_int
import requests
import time
import random

class Runner:
    def __init__(self, cfg: RunnerConfig | None = None) -> None:
        self.cfg = cfg or RunnerConfig()

        # Registry (fetchers + backend mapping)
        self.registry_builder = RunnerRegistry(self.cfg)
        self.registry = self.registry_builder.registry
        self.backend_by_client = self.registry_builder.backend_by_client

        # Geo normalization (SimpleMaps indexes)
        self.geo = GeoNormalizer()

        # Aggregation module
        self.agg = Aggregation(self.geo)

        # Overrides + ratios
        self.customers_served_overrides: Dict[str, int] = self._load_customers_served_overrides()
        self.multi_state_ratios: Dict[str, Dict[str, float]] = self._load_state_ratios()
        self.VALID_BACKENDS = VALID_BACKENDS
    # -----------------------------
    # Small coercion helper (avoid silent drops in global totals)
    # -----------------------------
    # NOW IMPORTS from core.utils.to_int, keeping staticmethod for backward compat
    @staticmethod
    def _to_int(v: Any) -> int:
        return to_int(v)

    # -----------------------------
    # Config loaders
    # -----------------------------
    @staticmethod
    def _load_json_list(path: str) -> List[Dict[str, Any]]:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except FileNotFoundError:
            return []
        except Exception:
            return []

    def _load_customers_served_overrides(self) -> Dict[str, int]:
        """
        Reads cfg.missing_customers_served_config_path and returns {client_id: served_int}.
        The override is intended to be authoritative.
        """
        overrides: Dict[str, int] = {}
        rows = self._load_json_list(self.cfg.missing_customers_served_config_path)

        for r in rows:
            if not isinstance(r, dict):
                continue

            cid = (r.get("client_id") or "").strip()
            if not cid:
                continue

            val = r.get("customers_served")
            try:
                if isinstance(val, str):
                    val = val.replace(",", "").strip()
                iv = int(val)
            except Exception:
                continue

            if iv > 0:
                overrides[cid] = iv

        return overrides

    def _load_state_ratios(self) -> Dict[str, Dict[str, float]]:
        """
        Reads cfg.multi_state_ratios_config_path.
        Input shape:
          [
            {"client_id": "...", "ratio": {"VA": 0.5, "WV": 0.5}},
            ...
          ]
        Output:
          { "client_id": {"VA": 0.5, "WV": 0.5} } (normalized to sum to 1.0)

        Notes:
          - uppercases state keys
          - drops non-positive/invalid numbers
          - keeps entries with >=2 states
        """
        out: Dict[str, Dict[str, float]] = {}
        rows = self._load_json_list(self.cfg.multi_state_ratios_config_path)
        if not rows:
            return out

        for r in rows:
            if not isinstance(r, dict):
                continue

            cid = (r.get("client_id") or "").strip()
            ratio = r.get("ratio")
            if not cid or not isinstance(ratio, dict):
                continue

            cleaned: Dict[str, float] = {}
            for k, v in ratio.items():
                state = str(k).strip().upper() if k else ""
                if not state:
                    continue
                try:
                    fv = float(v)
                except Exception:
                    continue
                if fv <= 0:
                    continue
                cleaned[state] = fv

            if len(cleaned) < 2:
                continue

            s = sum(cleaned.values())
            if s <= 0:
                continue

            normed = {st: (val / s) for st, val in cleaned.items()}
            # NaN guard
            if any(not (val == val) for val in normed.values()):
                continue

            out[cid] = normed

        return out

    # -----------------------------
    # Registry ops
    # -----------------------------
    def rebuild_registry(self) -> None:
        self.registry_builder.rebuild_registry()
        self.registry = self.registry_builder.registry
        self.backend_by_client = self.registry_builder.backend_by_client

        # refresh config-derived maps (files may have changed)
        self.customers_served_overrides = self._load_customers_served_overrides()
        self.multi_state_ratios = self._load_state_ratios()

    def list_clients(self, *, backend: Optional[str] = None) -> List[str]:
        if backend is None:
            return sorted(self.registry.keys())
        if backend not in self.VALID_BACKENDS:
            raise ValueError(f"Unknown backend '{backend}'. Valid: {sorted(self.VALID_BACKENDS)}")
        return self.registry_builder.list_clients(backend=backend)

    # -----------------------------
    # Overrides
    # -----------------------------
    def _apply_customers_served_override(self, client_id: str, payload: Any) -> None:
        """
        Served override ALWAYS wins when configured.
        This ensures Aggregation attributes the override into total_customers_served_reported.
        """
        if not isinstance(payload, dict):
            return

        override = self.customers_served_overrides.get(client_id)
        if override is None:
            return

        if "total_customers_served" in payload:
            payload["total_customers_served_scraped"] = payload.get("total_customers_served")

        payload["total_customers_served"] = int(override)
        payload["customers_served_source"] = "override"
        payload["customers_served_override_file"] = self.cfg.missing_customers_served_config_path

    def _is_retryable_error(self, e: Exception) -> bool:
        # SSL verification failures: never retry (won't change)
        if isinstance(e, requests.exceptions.SSLError):
            return False

        # HTTP errors: retry only 429 + 5xx
        if isinstance(e, requests.exceptions.HTTPError):
            resp = getattr(e, "response", None)
            code = getattr(resp, "status_code", None)
            if code in (429, 500, 502, 503, 504):
                return True
            return False

        # Timeouts / connection issues / remote disconnects: retry
        if isinstance(e, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)):
            return True

        # Fallback string match for wrapped urllib3 errors
        msg = str(e)
        if "Max retries exceeded" in msg or "timed out" in msg:
            return True

        return False

    def _fetch_with_retry(
        self,
        client_id: str,
        fetcher: Callable[[], Any],
        *,
        max_attempts: int = 5,
        base_delay_s: float = 0.8,
        max_delay_s: float = 8.0,
        backoff: float = 2.0,
        jitter_frac: float = 0.25,
    ) -> Any:
        last_exc: Exception | None = None

        for attempt in range(1, max_attempts + 1):
            try:
                payload = fetcher()
                # annotate (optional, but handy for debugging)
                if isinstance(payload, dict):
                    payload.setdefault("_retry_attempts", attempt)
                return payload
            except Exception as e:
                last_exc = e
                if attempt >= max_attempts or not self._is_retryable_error(e):
                    raise

                delay = min(max_delay_s, base_delay_s * (backoff ** (attempt - 1)))
                jitter = delay * jitter_frac
                sleep_s = max(0.0, delay + random.uniform(-jitter, +jitter))

                print(
                    f"[retry] {client_id} attempt {attempt}/{max_attempts-1} failed: "
                    f"{type(e).__name__}: {e} (sleep {sleep_s:.2f}s)"
                )
                time.sleep(sleep_s)

        assert last_exc is not None
        raise last_exc

    # -----------------------------
    # Core runners
    # -----------------------------
    def collect_one(self, client_id: str) -> Dict[str, Any]:
        """
        Single-client run that returns the SAME snapshot shape as collect_all().
        This fixes --client mode so downstream aggregation/state_totals works.
        """
        if client_id not in self.registry:
            raise KeyError(f"Unknown client_id '{client_id}'")

        fetcher = self.registry[client_id]
        backend = self.backend_by_client.get(client_id)

        # --- literally the same snapshot shape as collect_all() ---
        snapshot: Dict[str, Any] = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "schema_version": self.cfg.schema_version,
            "clients": {},
            "global_totals": {"total_customers_out": 0, "total_customers_served": 0},
            "filters": {
                "backends": None,
                "client": client_id,
            },
            "customers_served_overrides": {
                "path": self.cfg.missing_customers_served_config_path,
                "count": len(self.customers_served_overrides),
            },
            "multi_state_ratios": {
                "path": self.cfg.multi_state_ratios_config_path,
                "count": len(self.multi_state_ratios),
                "by_client": self.multi_state_ratios,
            },
        }

        total_out = 0
        total_served = 0

        try:
            payload = self._fetch_with_retry(client_id, fetcher, max_attempts=3)
            if isinstance(payload, dict):
                payload.setdefault("schema_version", self.cfg.schema_version)
                payload.setdefault("backend", backend)
            self._apply_customers_served_override(client_id, payload)
        except Exception as e:
            payload = {"error": str(e)}


        # IMPORTANT: match collect_all() exactly (no wrapper)
        snapshot["clients"][client_id] = payload

        if isinstance(payload, dict) and not payload.get("error"):
            total_out += self._to_int(payload.get("total_customers_out"))
            total_served += self._to_int(payload.get("total_customers_served"))

        snapshot["global_totals"]["total_customers_out"] = total_out
        snapshot["global_totals"]["total_customers_served"] = total_served
        return snapshot


    def collect_all(self, *, backends: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        backend_set: Optional[set[str]] = None
        if backends is not None:
            backend_set = set(backends)
            unknown = backend_set - self.VALID_BACKENDS
            if unknown:
                raise ValueError(f"Unknown backend(s): {sorted(unknown)}. Valid: {sorted(self.VALID_BACKENDS)}")

        snapshot: Dict[str, Any] = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "schema_version": self.cfg.schema_version,
            "clients": {},
            "global_totals": {"total_customers_out": 0, "total_customers_served": 0},
            "filters": {"backends": sorted(backend_set) if backend_set is not None else None},
            "customers_served_overrides": {
                "path": self.cfg.missing_customers_served_config_path,
                "count": len(self.customers_served_overrides),
            },
            "multi_state_ratios": {
                "path": self.cfg.multi_state_ratios_config_path,
                "count": len(self.multi_state_ratios),
                "by_client": self.multi_state_ratios,
            },
        }

        total_out = 0
        total_served = 0
        for client_id, fetcher in self.registry.items():
            backend = self.backend_by_client.get(client_id)
            if backend_set is not None and backend not in backend_set:
                continue

            try:
                payload = self._fetch_with_retry(client_id, fetcher, max_attempts=3)
                if isinstance(payload, dict):
                    payload.setdefault("schema_version", self.cfg.schema_version)
                    payload.setdefault("backend", backend)
                self._apply_customers_served_override(client_id, payload)
            except Exception as e:
                payload = {"error": str(e)}

            snapshot["clients"][client_id] = payload

            if isinstance(payload, dict) and not payload.get("error"):
                total_out += self._to_int(payload.get("total_customers_out"))
                total_served += self._to_int(payload.get("total_customers_served"))


        snapshot["global_totals"]["total_customers_out"] = total_out
        snapshot["global_totals"]["total_customers_served"] = total_served
        return snapshot

    # -----------------------------
    # Aggregation pass-through
    # -----------------------------
    def compute_client_summary(
        self,
        snapshot: Dict[str, Any],
        *,
        include_counties: bool = True,
        max_counties: Optional[int] = 50,
    ) -> List[Dict[str, Any]]:
        return self.agg.compute_client_summary(snapshot, include_counties=include_counties, max_counties=max_counties)

    def compute_state_and_county_totals(self, snapshot: Dict[str, Any]):
        return self.agg.compute_state_and_county_totals(snapshot)
