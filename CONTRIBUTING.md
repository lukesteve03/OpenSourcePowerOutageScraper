# Contributing to PowerOutageScraper

Thanks for your interest in contributing! The easiest and most impactful way to contribute is adding support for new utilities.

## Adding a New Utility (Config-Driven — No Code Required)

Most utilities use one of the 14 supported backend types. Adding them requires just a JSON config entry.

### Step 1: Identify the backend type

Open the utility's outage map in a browser, open DevTools (Network tab), and look at the API calls. Match what you see:

| If you see... | Backend | Config file |
|---|---|---|
| `/arcgis/rest/services/.../MapServer/.../query` | esri | `esri_sources.json` |
| `kubra.io/stormcenter/api/v1/stormcenters/` | kubra | `kubra_sources.json` |
| `kubra.io/.../public/reports/` with boundaries/outages | kubra_v2 | `kubra_v2_sources.json` |
| `outagemap-data.cloud.coop/...summary.json` | cloud_coop | `cloud_coop_sources.json` |
| DataCapable county-level JSON list | datacapable | `datacapable_sources.json` |
| `utilisocial.io/datacapable/v2/.../events` | datacapable_v2 | `datacapable_v2_sources.json` |
| `OutageEventJSON` (WEC family) | outageeventjson | `outageeventjson_sources.json` |
| PacifiCorp `listID.json` | pacificorp | `pacificorp_sources.json` |
| `{"d": "<json string>"}` response | dstring | `dstring_sources.json` |
| SienaTech WebMaps JSON | sienatech | `sienatech_sources.json` |
| OMSWebMap ASMX XML | omswebmap | `omswebmap_sources.json` |
| NISC GWT-RPC binary | gwt_rpc | `gwt_rpc_sources.json` |
| OutageEntry/CFA AJAX | outageentry | `outageentry_sources.json` |
| OSI Public Outage Portal | pop | `pop_sources.json` |

### Step 2: Add the config entry

Open the appropriate JSON file in `outage-scraper/config/sources_config/` and add an entry. Example for ESRI:

```json
{
    "id": "myutility_ST",
    "utility": "My Utility Company",
    "region": "ST",
    "service_url": "https://example.com/arcgis/rest/services/OutageMap/MapServer",
    "layer_id": 0,
    "where": "1=1",
    "out_fields": "*",
    "field_map": {
        "county": "COUNTY_NAME",
        "customers_out": "CUST_OUT",
        "customers_served": "CUST_SERVED"
    }
}
```

Key fields:
- **`id`**: Unique identifier, format `utilityname_ST` (state code). This becomes the `client_id`.
- **`utility`**: Human-readable utility name.
- **`region`**: Two-letter state code, or `ST1_ST2` for multi-state utilities.
- **`field_map`**: Maps the backend's field names to our canonical names.

### Step 3: Test it

```bash
# Run just your new collector
docker compose run --rm scraper python -m core.entrypoints.scrape --client myutility_ST --no-write
```

If it prints JSON output with `total_customers_out` and `data`, you're done.

### Step 4: Submit a PR

That's it — one JSON entry.

---

## Adding a Custom Collector (Code Required)

If the utility uses a unique API that doesn't match any existing backend:

### Step 1: Create the collector

Create a new file in `outage-scraper/core/registry/collectors/`:

```python
# core/registry/collectors/my_utility.py
from __future__ import annotations
from typing import Any, Dict, List, Optional, Tuple
from core.registry.base_collectors.client_base import BaseOutageClient

class MyUtilityClient(BaseOutageClient):
    DATA_URL = "https://api.myutility.com/outages"

    def __init__(self) -> None:
        super().__init__(utility="My Utility Company", region="ST")

    def fetch_raw(self) -> Any:
        r = self.session.get(self.DATA_URL, timeout=30)
        r.raise_for_status()
        return r.json()

    def _extract_totals(self, raw: Any) -> Tuple[int, Optional[int], Optional[int]]:
        total_out = self._to_int(raw.get("customersAffected"))
        total_served = self._to_int_or_none(raw.get("customersServed"))
        events = self._to_int_or_none(raw.get("outageCount"))
        return total_out, total_served, events

    def _normalize_data(self, raw: Any) -> List[Dict[str, Any]]:
        rows = []
        for item in raw.get("outages", []):
            rows.append({
                "state": "ST",
                "area_name": item.get("county", "Unknown"),
                "county_name": item.get("county"),
                "customers_out": self._to_int(item.get("affected")),
                "customers_served": self._to_int_or_none(item.get("served")),
                "outage_events": 1,
                "etr": item.get("estimatedRestoration"),
                "start_time": item.get("startTime"),
                "percent_customers_out": None,
                "source_type": "vendor_json",
                "raw": item,
            })
        return rows
```

### Step 2: Register it

In `core/registry/runner_registry.py`, add to the `_register_custom_clients` method:

```python
from core.registry.collectors.my_utility import MyUtilityClient

self._reg["myutility_ST"] = lambda: MyUtilityClient().fetch_formatted()
```

### Step 3: Test and submit

```bash
docker compose run --rm scraper python -m core.entrypoints.scrape --client myutility_ST --no-write
```

---

## Development Setup

```bash
git clone https://github.com/yourusername/PowerOutageScraper.git
cd PowerOutageScraper
cp .env.example .env
docker compose up
```

### Useful commands

```bash
# List all registered clients
docker compose run --rm scraper python -m core.entrypoints.scrape --list

# List supported backends
docker compose run --rm scraper python -m core.entrypoints.scrape --list-backends

# Run a single collector (no file output)
docker compose run --rm scraper python -m core.entrypoints.scrape --client fpl_FL --no-write

# Run only one backend type
docker compose run --rm scraper python -m core.entrypoints.scrape --backend esri --no-write
```

---

## Code Style

- Python 3.11+
- Type hints on all function signatures
- `from __future__ import annotations` at the top of every file
- Shared helpers live in `core/operations/utils.py` — don't duplicate `_to_int` etc.
- All collectors must return the `fetch_formatted()` contract (see `BaseOutageClient` docstring)

---

## Reporting Issues

When filing a bug, please include:
- Which collector(s) are affected (the `client_id`)
- The error message from logs
- Whether the utility's outage map loads in a browser (to distinguish scraper bugs from utility downtime)