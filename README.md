# PowerOutageScraper

Real-time US power outage data aggregator covering **261 utilities** across **50 states**. Collects, normalizes, and stores outage data every 20 minutes with economic impact estimates using UC Berkeley's ICE and POET methodologies.

## What It Does

- **Scrapes** outage data from 14 different backend types (ESRI, Kubra, DataCapable, Cloud Coop, and more)
- **Normalizes** raw utility data into a consistent schema at client, state, and county levels
- **Geo-normalizes** area labels to canonical US county names (city→county, ZIP→county, PLSS→county, etc.)
- **Estimates economic impact** using ICE (direct customer interruption costs) and POET (GDP-proxy macroeconomic losses)
- **Stores** time-series data in Postgres for historical analysis
- **Serves** a REST API for real-time outage and cost data
- **Visualizes** data in Grafana dashboards

## Quick Start

```bash
git clone https://github.com/yourusername/PowerOutageScraper.git
cd PowerOutageScraper
cp .env.example .env
docker compose up
```

This starts Postgres, the scraper, the API, and Grafana. The scraper runs once and exits; trigger another run with `docker compose up scraper`.

- **API:** http://localhost:5000/api/outages/latest
- **Grafana:** http://localhost:3000

## API Endpoints

| Endpoint | Description |
|----------|-------------|
| `GET /api/outages/latest` | Latest state-level snapshot with national cost headline |
| `GET /api/outages/stats` | Pipeline health, backend breakdown |
| `GET /api/outages/counties/{state}` | County breakdown with cost data |
| `GET /api/outages/costs/latest` | Full national ICE/POET cost summary |
| `GET /api/outages/costs/counties/{state}` | Per-county cost breakdown |
| `GET /api/outages/costs/history?days=N` | National cost time series |
| `GET /api/outages/history?days=N` | National outage time series (max 90 days) |
| `GET /api/outages/history/{state}?days=N` | Per-state outage time series |
| `GET /api/health` | Health check |

## Architecture

```
261 Utility APIs → scrape.py (Runner) → JSON on disk
                                          ↓
                   monitor_costs.py (ICE/POET) → same run dir
                                          ↓
                   pipeline.py → sync to /data/latest/ → Postgres
                                                           ↓
                                              Grafana + REST API
```

Every run writes to a timestamped directory (`/data/runs/YYYYMMDD/HHMMSSZ/`) and syncs to `/data/latest/`. All database writes are idempotent upserts.

## Supported Backends

| Backend | Type | Description |
|---------|------|-------------|
| ESRI | Config-driven | ArcGIS MapServer/FeatureServer with pagination |
| Kubra | Config-driven | KUBRA storm center (summary + thematic areas) |
| Kubra v2 | Config-driven | KUBRA v2 (boundaries → outages → summary fallback) |
| Cloud Coop | Config-driven | cloud.coop hosted outage maps |
| DataCapable | Config-driven | DataCapable county-level JSON |
| DataCapable v2 | Config-driven | DataCapable v2 events with additionalProperties |
| OutageEventJSON | Config-driven | WEC-family event endpoints |
| PacifiCorp | Config-driven | PacifiCorp list*.json |
| D-String | Config-driven | `{"d": "<json string>"}` format |
| SienaTech | Config-driven | SienaTech WebMaps JSON |
| OMSWebMap | Config-driven | OMS ASMX XML endpoints |
| GWT-RPC | Config-driven | NISC GWT-RPC binary protocol |
| OutageEntry | Config-driven | OutageEntry/CFA AJAX |
| POP | Config-driven | OSI Public Outage Portal |

## Adding a New Utility

Most utilities require **zero code** — just add a JSON config entry. See [CONTRIBUTING.md](CONTRIBUTING.md) for the full guide.

Quick version: identify the backend type, add an entry to the matching config file in `outage-scraper/config/sources_config/`, and test with:

```bash
docker compose run --rm scraper python -m core.entrypoints.scrape --client myutility_ST --no-write
```

## Economic Impact Methodology

Cost estimates use two complementary models from the Berkeley Lab, run independently at the county level and aggregated nationally.

### Input Data

| Source | Description |
|--------|-------------|
| Outage data | `customers_out` at county level (from scraper) |
| State served totals | `customers_served_reported` from `state_totals.json` |
| County population | Census 2024 estimates |
| County GDP | BEA CAGDP1 Levels |
| State customer mix | EIA-861 residential/commercial/industrial fractions |
| FIPS reference | State + county → 5-digit FIPS code mapping |

### County Universe & Exposure Policy

A county is included in modeling if it exists in the FIPS reference and has a valid population entry. GDP is not required for inclusion.

For each county's exposure denominator: use measured county `customers_served` if available, otherwise allocate the state's total proportionally by county population. This guarantees `affected_fraction = customers_out / served_denominator` with a defensible denominator at all times.

### ICE Model (Direct Customer Cost)

ICE estimates direct customer interruption cost, weighted by customer class:

```
weighted_rate = res_share × res_rate + com_share × com_rate + ind_share × ind_rate
ICE_hourly    = customers_out × weighted_rate
ICE_daily     = ICE_hourly × 24
```

Default rates (USD per customer-hour): Residential $0.40, Commercial $6.00, Industrial $12.00. State-level customer mix from EIA-861 determines the weighting.

### POET Model (GDP-Proxy Loss)

POET estimates macroeconomic output loss using a duration-sensitive non-linear curve based on Sue Wing et al. (2025), *Nature Communications* 16, 3335:

```
loss_fraction(d) = poet_a × d^poet_b        (default: a=0.013, b=0.738)
gdp_window       = (annual_gdp / 365) × duration_days
gdp_loss         = gdp_window × loss_fraction(d) × affected_fraction × k_gdp
```

Calibrated to: 1 day → 1.3%, 3 days → 2.6%, 14 days → 10.4% GDP loss. Low/base/high uncertainty bands via `k_gdp` (±15%) and penetration gamma multipliers.

### Headline Selection

| Outage Duration | Recommended Headline |
|----------------|---------------------|
| ≤ 24 hours | ICE direct cost |
| > 24 hours | Hybrid: residential ICE + POET macro loss |

### Adjustable Parameters

`outage_duration_days`, `poet_a`, `poet_b`, `k_gdp`, ICE rates per segment, and state mix weights are all configurable via CLI flags or config files, enabling scenario modeling (1-day vs 3-day event, etc.).

### Typical Output Scale

For ~380k customers out nationally: ICE ≈ $9–10M/day, POET ≈ $5–6M/day. Consistent with real-world outage cost research.

### Limitations

This model estimates the economic impact of outages observed in a given scrape snapshot. It does not estimate true national blackout losses, long-term infrastructure damage, or cascading supply-chain impacts. County-level data quality varies by utility, and some utilities provide only state-level aggregates.

## Project Structure

```
PowerOutageScraper/
├── outage-scraper/           # Scraper + pipeline
│   ├── core/
│   │   ├── entrypoints/      # CLI and orchestration (scrape, pipeline, runner)
│   │   ├── operations/       # Business logic (utils, transforms, monitors, scripts)
│   │   └── registry/         # Collector implementations (base classes + concrete)
│   ├── config/               # Source configs, metadata, DB schema
│   └── us_region_data/       # Reference CSVs (FIPS, GDP, population, SimpleMaps)
├── outage-api/               # Flask REST API
├── deploy/                   # Kubernetes manifests
└── docker-compose.yml        # Local development
```

## Deployment

### Docker Compose (local)

```bash
docker compose up
```

### Kubernetes (production)

```bash
cd outage-scraper && docker build -t <registry>/power-scraper:latest .
cd ../outage-api && docker build -t <registry>/outage-api:latest .
kubectl apply -f deploy/stack.yaml
```

See `deploy/` for the full k8s manifests (postgres, scraper cronjob, API, grafana).

### Backfill historical data

```bash
docker compose run --rm scraper python -m core.operations.scripts.backfill
```

## Data Sources

This project aggregates publicly available outage data from utility company websites. Reference data:

- [SimpleMaps](https://simplemaps.com/) — US counties, cities, neighborhoods, ZIP codes
- [Bureau of Economic Analysis](https://apps.bea.gov/) — County GDP (CAGDP1 Levels)
- [US Census Bureau](https://www.census.gov/) — County population estimates
- [EIA-861](https://www.eia.gov/electricity/data/eia861/) — Utility customer counts
- [DOT FIPS Reference](https://data.transportation.gov/) — State/county FIPS codes

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to add new utilities, set up a development environment, and submit changes.

## License

MIT License — see [LICENSE](LICENSE).