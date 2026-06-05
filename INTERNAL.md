# PowerOutageScraper — Agent Reference

You are working on a multi-backend power outage data aggregator. This document is the complete reference for the codebase, architecture, data flow, deployment, and known issues.

---

## 1. Project Overview

PowerOutageScraper collects real-time power outage data from ~261 US utility companies across 14 different backend types (ESRI, Kubra, Cloud Coop, DataCapable, etc.). It normalizes the data to a common schema, aggregates it at client/state/county levels, computes economic impact using UC Berkeley's ICE and POET methodologies, and stores everything in Postgres for visualization via Grafana and a public REST API.

### Design Goals
- Easy to add new utility backends (config-driven where possible)
- Stable enough for 24/7 operation (partial failures are expected and handled)
- Good data quality (authoritative payload totals, diagnostic row sums, geo normalization)
- Open-source friendly (clean separation of code, config, and secrets)

---

## 2. Repository Layout (Post-Refactor)

```
PowerOutageScraper/
├── LICENSE                    # MIT License
├── README.md                  # Public documentation
├── CONTRIBUTING.md            # How to add new collectors
├── .env.example              # Template for environment variables
├── .env                      # Local secrets (gitignored)
├── .gitignore
├── docker-compose.yml         # Local dev deployment
├── outage-scraper/
│   ├── Dockerfile
│   ├── main.py               # Entry point → pipeline.main()
│   ├── requirements.txt
│   ├── config/
│   │   ├── metadata/       # Reference data
│   │   │   ├── target_population.json
│   │   │   ├── county_population_2024.json
│   │   │   ├── state_customer_mix_2024.json
│   │   │   ├── multi_state_ratios.json
│   │   │   ├── missing_customers_served.json
│   │   │   └── plss_cache.json
│   │   ├── postgres/init/schema.sql
│   │   └── sources_config/   # Per-backend JSON configs
│   │       ├── esri_sources.json
│   │       ├── kubra_sources.json
│   │       ├── kubra_v2_sources.json
│   │       ├── cloud_coop_sources.json
│   │       ├── datacapable_sources.json
│   │       ├── datacapable_v2_sources.json
│   │       ├── outageeventjson_sources.json
│   │       ├── pacificorp_sources.json
│   │       ├── dstring_sources.json
│   │       ├── sienatech_sources.json
│   │       ├── omswebmap_sources.json
│   │       ├── gwt_rpc_sources.json
│   │       ├── outageentry_sources.json
│   │       └── pop_sources.json
│   ├── core/
│   │   ├── __init__.py
│   │   ├── entrypoints/           # CLI and orchestration
│   │   │   ├── runner.py          # Runner: retry logic, collect_all/collect_one
│   │   │   ├── scrape.py         # CLI entry: args → Runner → JSON on disk
│   │   │   └── pipeline.py      # Orchestrator: scrape → costs → sync → DB ingest
│   │   ├── operations/           # Core business logic
│   │   │   ├── utils.py         # Shared helpers (to_int, safe_load_json, etc.)
│   │   │   ├── transform/       # Data transformation
│   │   │   │   ├── aggregation.py          # Client summary, state/county totals
│   │   │   │   └── geo_normalization.py   # County/city/ZIP/PLSS → canonical county
│   │   │   ├── monitor/        # Monitoring and analysis
│   │   │   │   ├── monitor_costs.py       # ICE/POET economic impact calculator
│   │   │   │   └── monitor_coverage.py    # Coverage analysis
│   │   │   └── scripts/
│   │   │       ├── backfill.py           # Bulk re-ingest from NAS runs/ into Postgres
│   │   │       ├── build_consumer_mix.py # Build state customer mix from EIA861
│   │   │       └── build_county_population_baseline.py  # Build county pop from Census
│   │   └── registry/            # Collector implementations
│   │       ├── __init__.py
│   │       ├── runner_registry.py  # Registry: maps client_id → fetcher callable
│   │       ├── base_collectors/  # ABC + 14 backend base classes
│   │       │   ├── client_base.py      # BaseOutageClient ABC
│   │       │   ├── esri_base.py
│   │       │   ├── kubra_base.py
│   │       │   ├── kubra_v2_base.py
│   │       │   ├── cloud_coop_base.py
│   │       │   ├── datacapable_county_base.py
│   │       │   ├── datacapable_v2_events_base.py
│   │       │   ├── outageeventjson_base.py
│   │       │   ├── pacificorp_list_base.py
│   │       │   ├── d_string_events_base.py
│   │       │   ├── omswebmap_base.py
│   │       │   ├── gwt_rpc_base.py
│   │       │   ├── outageentry_base.py
│   │       │   ├── sienatech_base.py
│   │       │   └── pop_base.py
│   │       └── collectors/       # Concrete per-utility collectors (22 total)
│   │           ├── centerpoint.py
│   │           ├── coned.py
│   │           ├── duke_energy.py
│   │           ├── epb_TN_GA.py
│   │           ├── eversource_ct.py
│   │           ├── eversource_ma.py
│   │           ├── eversource_nh.py
│   │           ├── fpl.py
│   │           ├── gmp_vt.py
│   │           ├── heco_HI.py
│   │           ├── idaho_power.py
│   │           ├── kub_TN.py
│   │           ├── mlgw_TN.py
│   │           ├── n_venergy.py
│   │           ├── outagewatch_midamerican.py
│   │           ├── ppl_pa.py
│   │           ├── pse_wa.py
│   │           ├── rie_RI.py
│   │           ├── sce.py
│   │           ├── sdge.py
│   │           └── srp_AZ.py
│   └── us_region_data/         # Reference CSVs (SimpleMaps, FIPS, GDP, etc.)
├── outage-api/
│   ├── Dockerfile
│   ├── app.py                 # Flask REST API
│   └── requirements.txt
└── test_data/                 # Sample data for testing
```

---

## 3. Data Flow

```
                    ┌─────────────────────────────┐
                    │  261 Utility APIs (internet) │
                    └──────────────┬──────────────┘
                                   │
                    ┌──────────────▼──────────────┐
                    │     scrape.py (Runner)       │
                    │  Fetches → normalizes →      │
                    │  writes JSON to run dir      │
                    └──────────────┬──────────────┘
                                   │
              /data/runs/YYYYMMDD/HHMMSSZ/
              ├── run_meta.json
              ├── raw_data_snapshot.json
              ├── client_summary.json
              ├── state_totals.json
              └── county_totals.json
                                   │
                    ┌──────────────▼──────────────┐
                    │   monitor_costs.py (POET/ICE)│
                    │  Reads run dir → writes cost │
                    │  outputs to SAME run dir     │
                    └──────────────┬──────────────┘
                                   │
              (added to same run dir)
              ├── outage_cost_summary.json
              ├── county_costs.json
              └── state_costs.json
                                   │
                    ┌──────────────▼──────────────┐
                    │    pipeline.py (sync)        │
                    │  Copies run dir → /data/latest│
                    └──────────────┬──────────────┘
                                   │
                    ┌──────────────▼──────────────┐
                    │    pipeline.py (DB ingest)   │
                    │  Reads run dir → Postgres    │
                    └──────────────┬──────────────┘
                                   │
                    ┌──────────────▼──────────────┐
                    │         Postgres             │
                    │  7 tables (see schema)       │
                    └──────┬───────────┬──────────┘
                           │           │
                    ┌──────▼──┐  ┌─────▼─────┐
                    │ Grafana │  │ outage-api │
                    │ (LAN)   │  │ (public)   │
                    └─────────┘  └────────────┘
```

### Output Layout on Disk

```
/data/
├── latest/                          # Always overwritten with most recent everything
│   ├── run_meta.json
│   ├── client_summary.json
│   ├── state_totals.json
│   ├── county_totals.json
│   ├── outage_cost_summary.json
│   ├── county_costs.json
│   ├── state_costs.json
│   └── pipeline.json
└── runs/                            # Archived per-run, ALL outputs
    └── YYYYMMDD/
        └── HHMMSSZ/
            ├── run_meta.json
            ├── raw_data_snapshot.json
            ├── client_summary.json
            ├── state_totals.json
            ├── county_totals.json
            ├── outage_cost_summary.json
            ├── county_costs.json
            ├── state_costs.json
            └── pipeline.json
```

---

## 4. Pipeline Steps

The pipeline runs every 20 minutes via k8s CronJob (or `python main.py` locally):

1. **SCRAPE** — `scrape.py` calls `Runner.collect_all()`, which fetches all 261 utilities with retry logic (exponential backoff, retryable errors only). Writes scrape outputs to `/data/runs/YYYYMMDD/HHMMSSZ/`.

2. **COSTS** — `monitor_costs.py` reads the same run dir, computes ICE (short-duration direct customer costs) and POET (GDP-proxy macroeconomic losses) per county, writes cost outputs to the same run dir.

3. **SYNC** — Pipeline copies all outputs from the run dir to `/data/latest/` (overwrite).

4. **DB INGEST** — Pipeline reads from the run dir and upserts into 7 Postgres tables (all idempotent via `ON CONFLICT DO UPDATE`).

### Exit Codes
- `0` — all clients succeeded
- `2` — some clients failed (normal — not all 261 APIs are always reachable)
- Other — fatal error

The k8s CronJob wraps the command to treat exit code 2 as success.

---

## 5. Collector Architecture

### Base Class: `BaseOutageClient` (ABC)

All collectors must return the same `fetch_formatted()` shape:

```python
{
    "utility": str,           # e.g. "Idaho Power Company"
    "region": str,            # e.g. "ID" or "IA_SD_IL" for multi-state
    "data": List[area_record],
    "total_customers_out": int,
    "total_customers_served": int | None,
    "outage_events": int | None,
}
```

Each `area_record` in `data`:

```python
{
    "state": str | None,
    "area_name": str,
    "county_name": str | None,
    "customers_out": int,
    "customers_served": int | None,
    "outage_events": int | None,
    "etr": str | None,           # ISO8601
    "start_time": str | None,    # ISO8601
    "percent_customers_out": float | None,
    "source_type": str,
    "raw": Any,                  # original provider data for debugging
}
```

### Backend Types

| Backend | Base Class | Config-driven? | Description |
|---------|-----------|----------------|-------------|
| esri | `BaseEsriClient` | Yes | ArcGIS MapServer layers with pagination |
| kubra | `BaseKubraClient` | Yes | KUBRA storm center (summary + thematic) |
| kubra_v2 | `BaseKubraV2Client` | Yes | KUBRA v2 (boundaries preferred, outages fallback) |
| cloud_coop | `BaseCloudCoopClient` | Yes | outagemap-data.cloud.coop summary.json |
| datacapable | `BaseDataCapableCountyClient` | Yes | DataCapable county-level JSON |
| datacapable_v2 | `BaseDataCapableV2EventsClient` | Yes | DataCapable v2 events with additionalProperties |
| outageeventjson | `BaseOutageEventJsonClient` | Yes | WEC-family OutageEventJSON endpoints |
| pacificorp | `BasePacifiCorpListClient` | Yes | PacifiCorp list*.json |
| dstring | `DStringEventsClient` | Yes | Feeds returning `{"d": "<json string>"}` |
| sienatech | `SienaTechBaseClient` | Yes | SienaTech WebMaps JSON |
| omswebmap | `BaseOmsWebMapMobileClient` | Yes | OMS ASMX XML endpoints |
| gwt_rpc | `BaseGwtRpcClient` | Yes | NISC GWT-RPC binary protocol |
| outageentry | `OutageEntryBaseClient` | Yes | OutageEntry/CFA AJAX endpoints |
| pop | `BasePopClient` | Yes | OSI Public Outage Portal |
| vendor_json | Various | No | Custom per-utility collectors (FPL, ConEd, etc.) |
| duke | `DukeEnergyClient` | No | Duke Energy (hardcoded jurisdictions) |

### Adding a New Backend

**Config-driven (preferred):** Add an entry to the appropriate JSON file in `config/sources_config/`. Example for a new ESRI source:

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

**Custom collector:** Create a new file in `core/registry/collectors/`, inherit `BaseOutageClient` from `core.registry.base_collectors.client_base`, implement `fetch_raw()`, `_extract_totals()`, `_normalize_data()`, and register in `core/registry/runner_registry.py`.

---

## 6. Key Modules (Post-Refactor)

### `core/operations/utils.py`
Single source of truth for shared helpers:
- `to_int(v, default=0)` / `to_int_or_none(v)` — safe int coercion
- `to_float(v)` / `to_float_or_none(v)` — safe float coercion
- `to_str(v)` / `clean_name(v)` — string normalization
- `ms_to_iso(ms)` — epoch-ms to ISO8601
- `parse_ts_or_none(v)` — pass-through for Postgres timestamptz
- `safe_load_json(path)` / `write_json(path, obj)` — file I/O

These are also exposed as static methods on `BaseOutageClient` (`self._to_int()`, etc.) so collectors don't need direct imports.

### `core/operations/transform/geo_normalization.py`
Normalizes raw area labels to canonical US county names. Resolution chain:
1. Direct county match (SimpleMaps uscounties)
2. City → county lookup (SimpleMaps uscities)
3. Neighborhood → county (SimpleMaps usneighborhoods)
4. ZIP → county (SimpleMaps uszips)
5. VT town → county (custom vt_towns.json)
6. NY town → county (custom CSV)
7. PLSS township/range → county (BLM API with JSON cache)
8. Embedded state codes: `LINCOLN(WY)` → state=WY, area=LINCOLN
9. Multi-value splitting: `ITHACA T` → strip trailing locality type
10. Fallback: title-cased input

### `core/operations/transform/aggregation.py`
Two main outputs:
- **Client summary:** Per-client outage/served totals with optional county breakdown
- **State & county totals:** Authoritative payload totals (never overwritten by row sums), multi-state ratio splitting for utilities spanning multiple states

Key rule: payload-level `total_customers_out` and `total_customers_served` are AUTHORITATIVE. County/area row sums are DIAGNOSTIC only.

### `core/operations/monitor/monitor_costs.py`
Economic impact calculator using two complementary models:
- **ICE** (Interruption Cost Estimate): Direct customer costs, weighted by residential/commercial/industrial mix. Recommended for outages ≤24h.
- **POET** (Power Outage Economics Tool): GDP-proxy macroeconomic losses with non-linear duration scaling. Based on Berkeley Lab / Nature Communications (Sue Wing et al. 2025).
- **Hybrid headline:** For outages >24h, uses residential ICE + POET macro loss.
- Low/base/high uncertainty bands via k_gdp and penetration gamma multipliers.

---

## 7. Database Schema

7 active tables in Postgres database `poweroutage`:

| Table | PK | Purpose |
|-------|-----|---------|
| `pipeline_runs` | `ts` | Pipeline execution metadata (duration, exit code) |
| `outage_runs` | `ts` | US-level rollups per scraper run |
| `client_outages` | `(ts, client_id)` | Per-client per-run outage data |
| `state_outages` | `(ts, state)` | Per-state per-run aggregates |
| `county_outages` | `(ts, state, county)` | Per-county per-run data (**largest table**) |
| `outage_cost_runs` | `ts` | Per-run cost summaries (ICE/POET) |
| `county_costs` | `(ts, state, county_norm)` | Per-county cost estimates |

All tables use idempotent upserts (`ON CONFLICT DO UPDATE`). No foreign keys (intentional — write-heavy append workload).

### Growth Rate
At 20-minute intervals with ~3000 counties reporting: ~216K county_outages rows/day, ~79M/year. Consider partitioning or TimescaleDB if performance degrades.

---

## 8. API Endpoints (`outage-api/app.py`)

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/outages/latest` | GET | Latest state-level snapshot + coverage |
| `/api/outages/stats` | GET | Pipeline health, national coverage, backend breakdown |
| `/api/outages/counties/<state>` | GET | County breakdown for a state (with cost data) |
| `/api/outages/costs/latest` | GET | Latest national ICE/POET cost summary |
| `/api/outages/costs/counties/<state>` | GET | Per-county cost breakdown |
| `/api/outages/costs/history` | GET | National cost time series |
| `/api/outages/history` | GET | National time series (max 90 days) |
| `/api/outages/history/<state>` | GET | Per-state time series |
| `/api/health` | GET | DB connectivity check |

All queries use parameterized SQL. No authentication (public data).

---

## 9. Deployment

### Local Development (docker-compose)

```bash
cd PowerOutageScraper
docker compose up
```

This starts postgres, scraper, outage-api, and grafana. Scraper runs once and exits; re-run with `docker compose up scraper`.

### Production (Kubernetes)

Deployed to a k3s or k8s cluster.

**Components:**
- `postgres` — Deployment, ClusterIP service, data on local SSD (not NAS)
- `power-scraper` — CronJob every 20 min, data on NAS
- `outage-api` — Deployment, ClusterIP service
- `grafana` — Deployment, NodePort 30300 (LAN only)

**Build & push:**
```bash
cd outage-scraper
docker build -t <registry>/power-scraper:latest .
docker push <registry>/power-scraper:latest

cd ../outage-api
docker build -t <registry>/outage-api:latest .
docker push <registry>/outage-api:latest
```

**Schema ConfigMap:**
```bash
kubectl -n power-outage create configmap postgres-init \
  --from-file=schema.sql=outage-scraper/config/postgres/init/schema.sql
```

**Secrets:**
```bash
kubectl -n power-outage create secret generic scraper-env \
  --from-env-file=.env
kubectl -n power-outage create secret generic postgres-creds \
  --from-literal=POSTGRES_USER=grafana \
  --from-literal=POSTGRES_PASSWORD=grafana \
  --from-literal=POSTGRES_DB=poweroutage
```

### Backfill (re-ingest historical data)

Run as a one-off pod that reads from the NAS runs/ directory:

```bash
kubectl -n power-outage run backfill \
  --image=<registry>/power-scraper:latest \
  --restart=Never --rm -it \
  --overrides='{
    "spec": {
      "nodeSelector": {"kubernetes.io/hostname": "<node>"},
      "containers": [{
        "name": "backfill",
        "image": "<registry>/power-scraper:latest",
        "command": ["python", "-m", "core.scripts.backfill"],
        "env": [
          {"name": "PGHOST", "value": "postgres.power-outage.svc.cluster.local"},
          {"name": "PGPORT", "value": "5432"},
          {"name": "PGUSER", "value": "grafana"},
          {"name": "PGDATABASE", "value": "poweroutage"},
          {"name": "PGPASSWORD", "value": "grafana"}
        ],
        "volumeMounts": [{"name": "data", "mountPath": "/data", "subPath": "<nas-subpath>"}]
      }],
      "volumes": [{"name": "data", "hostPath": {"path": "<nas-mount>", "type": "Directory"}}]
    }
  }'
```

The backfill script finds cost files in both the new layout (directly in the run dir) and legacy layout (`run_dir/import/`).

---

## 10. Environment Variables

| Variable | Used by | Description |
|----------|---------|-------------|
| `PGHOST` | scraper, backfill | Postgres host |
| `PGPORT` | scraper, backfill | Postgres port (default: 5432) |
| `PGDATABASE` | scraper, backfill | Database name (default: poweroutage) |
| `PGUSER` | scraper, backfill | Database user (default: grafana) |
| `PGPASSWORD` | scraper, backfill | Database password |
| `DATA_DIR` | scraper | Root data directory (default: /data) |
| `APP_DIR` | pipeline | Application directory (default: /app) |
| `SOURCES_CONFIG_DIR` | runner_registry | Path to sources_config/ (default: ./config/sources_config) |
| `METADATA_CONFIG_DIR` | runner_registry | Path to metadata/ (default: ./config/metadata) |
| `DB_HOST` | outage-api | Postgres host for Flask API |
| `DB_PORT` | outage-api | Postgres port for Flask API |
| `DB_NAME` | outage-api | Database name for Flask API |
| `DB_USER` | outage-api | Database user for Flask API |
| `DB_PASSWORD` | outage-api | Database password for Flask API |
| `ALLOWED_ORIGINS` | outage-api | CORS allowed origins |
| `DUKE_AUTH_HEADER` | scraper (secret) | Auth header for Duke Energy API |
| `HECO_AUTH_HEADER` | scraper (secret) | Auth header for Hawaiian Electric API |

---

## 11. Known Issues & Operational Notes

### Memory Usage
The scraper uses 3-6GB RAM during execution. Current k8s limit is 8Gi. The main contributor is `GeoNormalizer` loading all SimpleMaps CSVs into memory, plus the full raw snapshot being held in-memory. Future optimization: convert subprocess calls to direct imports (share one GeoNormalizer instance) or stream data instead of accumulating.

### Partial Failures Are Normal
Not all 261 utility APIs are always reachable. Exit code 2 means some clients failed but the run produced valid data. The pipeline continues through costs and DB ingest regardless.

### Postgres WAL Corruption
If the pod is killed mid-write, the WAL can corrupt. Fix with `pg_resetwal -f` then backfill. See the deployment runbook.

### County Outages Table Growth
~216K rows/day at current collection rate. Consider partitioning by month or using TimescaleDB if query performance degrades.

### Multi-State Utilities
Utilities like MidAmerican (IA/SD/IL) span multiple states. Their payload-level totals are split across states using configured ratios in `config/metadata/multi_state_ratios.json`. Without ratios, multi-state payload totals are NOT attributed to any state (conservative).

---

## 12. Refactoring Status & TODOs

### Completed (v2.0 Refactor)
- [x] **Directory restructure** — `core/` reorganized into `entrypoints/`, `operations/`, `registry/`
- [x] **Import rewrite** — All imports now use new paths:
  - `core.base_collectors.` → `core.registry.base_collectors.`
  - `core.collectors.` → `core.registry.collectors.`
  - `core.transform.` → `core.operations.transform.`
  - `core.runner.` → `core.entrypoints.`
  - `core.utils` → `core.operations.utils`
- [x] Base class unification — All base collectors now inherit `BaseOutageClient`
- [x] Dead code removal — Removed `Runner.export()` and `Runner.print_summary()`
- [x] `TARGET_POPULATION` — Moved to `config/metadata/target_population.json`
- [x] `BaseOutageClient` exports — Added proper `__init__.py` in base_collectors/
- [x] Path fixes for Docker — REPO_ROOT and _SCRIPT_DIR now resolve correctly in container
- [x] SCRAPER_SCRIPT / COST_SCRIPT paths — Fixed in pipeline.py
- [x] **Tested in Docker** — Scraper runs successfully end-to-end
- [x] **`CONTRIBUTING.md`** — Completed (Contibuting.md)
- [x] **`README.md`** — Completed

### Open TODOs
- [ ] **API connection pooling** — Flask API opens a new Postgres connection per request
- [ ] **API versioning** — Add `/api/v1/` prefix
- [ ] **Multi-arch Docker builds** — currently amd64 only
- [ ] **Scraper memory optimization** — investigate 3-6GB usage