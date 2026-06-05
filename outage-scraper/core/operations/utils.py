# core/utils.py
"""
Shared utility functions for the PowerOutageScraper pipeline.

This module is the SINGLE source of truth for type coercion helpers,
JSON I/O, and timestamp parsing used across collectors, aggregation,
pipeline ingest, and backfill.

Replaces the many per-file copies of _to_int, _safe_load_json, etc.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


# ---------------------------------------------------------------------------
# Integer coercion
# ---------------------------------------------------------------------------

def to_int(v: Any, default: int = 0) -> int:
    """
    Coerce *v* to int.  Handles None, bool, float, comma-separated strings.
    Returns *default* (0) on any failure.

    >>> to_int("1,234")
    1234
    >>> to_int(None)
    0
    >>> to_int("", default=-1)
    -1
    """
    try:
        if v is None:
            return default
        if isinstance(v, bool):
            return int(v)
        if isinstance(v, (int, float)):
            return int(v)
        if isinstance(v, str):
            s = v.replace(",", "").strip()
            if s == "":
                return default
            return int(float(s))
        return int(v)
    except Exception:
        return default


def to_int_or_none(v: Any) -> Optional[int]:
    """
    Like :func:`to_int` but returns ``None`` instead of a default on
    missing / unparseable values.

    >>> to_int_or_none("42")
    42
    >>> to_int_or_none(None) is None
    True
    >>> to_int_or_none("") is None
    True
    """
    try:
        if v is None:
            return None
        if isinstance(v, bool):
            return int(v)
        if isinstance(v, (int, float)):
            return int(v)
        if isinstance(v, str):
            s = v.replace(",", "").strip()
            if s == "":
                return None
            return int(float(s))
        return int(v)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Float coercion
# ---------------------------------------------------------------------------

def to_float(v: Any, default: float = 0.0) -> float:
    """Coerce *v* to float.  Returns *default* on failure."""
    try:
        if v is None:
            return default
        return float(v)
    except Exception:
        return default


def to_float_or_none(v: Any) -> Optional[float]:
    """Coerce *v* to float, returning ``None`` on failure or if *v* is None."""
    if v is None:
        return None
    try:
        return float(v)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# String helpers
# ---------------------------------------------------------------------------

def to_str(v: Any, default: str = "") -> str:
    """Safe str() that returns *default* for None."""
    if v is None:
        return default
    try:
        return str(v)
    except Exception:
        return default


def clean_name(v: Any) -> Optional[str]:
    """
    Normalize a raw name value: strip, replace underscores with spaces,
    collapse whitespace, title-case.  Returns None for empty/None input.
    """
    if v is None:
        return None
    s = str(v).strip()
    if not s:
        return None
    s = s.replace("_", " ")
    s = " ".join(s.split())
    return s.title()


# ---------------------------------------------------------------------------
# Timestamp helpers
# ---------------------------------------------------------------------------

def parse_ts_or_none(v: Any) -> Optional[str]:
    """
    Pass-through for ISO timestamp strings destined for Postgres
    ``timestamptz`` columns.  Returns ``None`` for empty values.
    """
    if not v:
        return None
    return str(v)


def ms_to_iso(ms: Any) -> Optional[str]:
    """
    Convert epoch-milliseconds to an ISO 8601 UTC string.
    Returns None on failure.

    >>> ms_to_iso(1700000000000)
    '2023-11-14T22:13:20+00:00'
    """
    try:
        ms_i = int(ms)
        return datetime.fromtimestamp(ms_i / 1000, tz=timezone.utc).isoformat()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# JSON I/O
# ---------------------------------------------------------------------------

def safe_load_json(path: Path) -> Any:
    """
    Read and parse a JSON file.  Returns ``None`` if the file doesn't
    exist or can't be parsed (never raises).
    """
    try:
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def write_json(path: Path, obj: Any) -> None:
    """Write *obj* as pretty-printed JSON to *path*, creating parents."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2), encoding="utf-8")