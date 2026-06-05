# core/base_collectors/client_base.py
"""
Base class for all outage collectors.

Every collector — whether ABC-inheriting or config-driven — MUST return
the same ``fetch_formatted()`` shape.  This module provides:

  1. ``BaseOutageClient`` (ABC) — the canonical base for collectors that
     implement ``fetch_raw`` / ``_extract_totals`` / ``_normalize_data``.

  2. Shared helper methods (``_to_int``, ``_to_int_or_none``, ``_ms_to_iso``,
     ``_clean_name``, ``_to_iso_or_none``) promoted from individual collectors
     so every subclass gets them for free.

  3. A documented ``area_record`` dict shape and ``fetch_formatted()`` return
     contract that downstream aggregation depends on.

Config-driven bases (Kubra v2, ESRI, Cloud Coop, etc.) that don't use the
ABC hooks can still inherit from ``BaseOutageClient`` to get the session
setup and helper methods — just override ``fetch_formatted()`` directly.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.operations.utils import (
    to_int,
    to_int_or_none,
    to_float_or_none,
    ms_to_iso,
    clean_name,
)


class BaseOutageClient(ABC):
    """
    Base class for all outage collectors.

    Subclasses MUST implement:
      - fetch_raw()
      - _extract_totals(raw)
      - _normalize_data(raw)  -> List[area_record]

    area_record (canonical shape for each "area" / county / event)::

        {
          "state": str | None,
          "area_name": str,
          "county_name": str | None,
          "customers_out": int,
          "customers_served": int | None,
          "outage_events": int | None,
          "etr": str | None,
          "start_time": str | None,
          "percent_customers_out": float | None,
          "source_type": str,
          "raw": Any,
        }

    fetch_formatted() return contract::

        {
          "utility": str,
          "region": str,
          "data": List[area_record],
          "total_customers_out": int,
          "total_customers_served": int | None,
          "outage_events": int | None,
        }
    """

    def __init__(self, utility: str, region: str) -> None:
        self.utility = utility
        self.region = region
        self.session = self._build_session()

    # ---------- hooks for subclasses ----------

    def _build_session(self) -> requests.Session:
        """Default bare session; subclasses can override headers etc."""
        return requests.Session()

    @abstractmethod
    def fetch_raw(self) -> Any:
        """Fetch provider-specific raw JSON/structure."""
        raise NotImplementedError

    @abstractmethod
    def _extract_totals(
        self, raw: Any
    ) -> Tuple[int, Optional[int], Optional[int]]:
        """
        Given raw JSON, return:
          (total_customers_out, total_customers_served, outage_events)
        'None' is allowed for served/events when not available.
        """
        raise NotImplementedError

    @abstractmethod
    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        """
        Shape raw provider data into a list of area_record dicts
        (see class docstring). This MUST return a list, even if
        you only have one aggregate row.
        """
        raise NotImplementedError

    # ---------- public API ----------

    def fetch_formatted(self) -> Dict[str, Any]:
        """
        Fetch, extract totals, normalize, and return the unified contract.

        Config-driven subclasses that don't use the 3-hook pattern
        should override this method directly.
        """
        raw = self.fetch_raw()
        total_out, total_served, events = self._extract_totals(raw)

        return {
            "utility": self.utility,
            "region": self.region,
            "data": self._normalize_data(raw),
            "total_customers_out": total_out,
            "total_customers_served": total_served,
            "outage_events": events,
        }

    # ---------- shared helpers (delegating to core.utils) ----------
    # Exposed as static/class methods so subclasses can call
    # self._to_int(v) without importing core.utils directly.

    @staticmethod
    def _to_int(v: Any, default: int = 0) -> int:
        """Coerce to int. See :func:`core.utils.to_int`."""
        return to_int(v, default)

    @staticmethod
    def _to_int_or_none(v: Any) -> Optional[int]:
        """Coerce to int or None. See :func:`core.utils.to_int_or_none`."""
        return to_int_or_none(v)

    @staticmethod
    def _to_float_or_none(v: Any) -> Optional[float]:
        """Coerce to float or None. See :func:`core.utils.to_float_or_none`."""
        return to_float_or_none(v)

    @staticmethod
    def _ms_to_iso(ms: Any) -> Optional[str]:
        """Epoch-ms to ISO string. See :func:`core.utils.ms_to_iso`."""
        return ms_to_iso(ms)

    @staticmethod
    def _clean_name(v: Any) -> Optional[str]:
        """Normalize a name. See :func:`core.utils.clean_name`."""
        return clean_name(v)

    @staticmethod
    def _to_iso_or_none(v: Any) -> Optional[str]:
        """Return stripped string or None if empty."""
        if v is None:
            return None
        s = str(v).strip()
        return s if s else None

    # ---------- session builder for browser-like headers ----------

    @staticmethod
    def _browser_session(*, verify_ssl: bool = True) -> requests.Session:
        """
        Build a session with common browser-like headers.
        Many base collectors duplicate this; call it from _build_session().
        """
        import urllib3

        s = requests.Session()
        if not verify_ssl:
            s.verify = False
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        s.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/123.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
        })
        return s

    # ---------- common default state inference ----------

    def _infer_single_state(self) -> Optional[str]:
        """
        If self.region is a 2-letter state code, return it uppercased.
        Returns None for multi-state regions like 'IA_SD_IL'.
        """
        r = self.region
        if isinstance(r, str) and len(r) == 2 and r.isalpha():
            return r.upper()
        return None