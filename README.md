<div align="center">
  <img src="web/logo.svg" alt="PoGeo" width="220">

  **AI-native, MCP-ready geospatial APIs for PostGIS**

  [![CI](https://github.com/vtavakkoli/PoGeo/actions/workflows/ci.yml/badge.svg)](https://github.com/vtavakkoli/PoGeo/actions/workflows/ci.yml)
  [![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB)](https://www.python.org/)
  [![FastAPI](https://img.shields.io/badge/FastAPI-009688)](https://fastapi.tiangolo.com/)
  [![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
</div>

PoGeo turns an allowlisted PostGIS catalog into secure GeoJSON APIs, vector tiles, MCP tools,
and a local-AI map assistant. It is designed as a focused modern geospatial server rather than a
line-by-line replacement for GeoServer.

The demonstration includes Vienna points of interest, a responsive Leaflet map, and an Ollama chat
interface. The model can inspect collections and execute validated spatial tools, but it cannot run
arbitrary SQL or access database credentials.
![PoGeo Screenshot](PoGeo.png)
## Highlights

- **FastAPI application** with OpenAPI, health/readiness checks, CORS, security headers, and metrics.
- **PostGIS-native querying** for bounding boxes, property filters, nearest neighbours, GeoJSON, and MVT.
- **MCP Streamable HTTP** tools and resources mounted at `/mcp`.
- **Ollama tool calling** through the same validated geospatial functions used by MCP and REST.
- **Catalog allowlist** for PostgreSQL schemas, tables, identifiers, properties, limits, and geometry.
- **Professional Docker Compose example** with PostGIS, optional Ollama, model provisioning, and tests.
- **Map-and-chat web application** served by PoGeo without a separate frontend build system.
- **Automated quality checks** with Ruff, pytest, coverage, HTML reports, and GitHub Actions.

## Architecture

```mermaid
graph TD
    UI[PoGeo Web App] --> API[FastAPI]
    GIS[GIS / Web Clients] --> API
    MCPCLIENT[AI Agent / MCP Client] --> MCP[MCP Streamable HTTP]
    API --> TOOLS[Shared PoGeo Tool Registry]
    MCP --> TOOLS
    OLLAMA[Ollama] <--> API
    OLLAMA --> TOOLS
    TOOLS --> VALIDATE[Catalog + Pydantic Validation]
    VALIDATE --> SQL[Parameterized PostGIS SQL]
    SQL --> POSTGIS[(PostgreSQL + PostGIS)]
```

REST, MCP, and Ollama do not maintain separate query implementations. They converge on the same
catalog, request models, geospatial service, and parameterized SQL builder.

## Quick start

### API, web application, and PostGIS

```bash
docker compose up --build -d postgis pogeo
```

Open:

- Web application: <http://localhost:8000>
- OpenAPI/Swagger: <http://localhost:8000/docs>
- Collections: <http://localhost:8000/collections>
- Metrics: <http://localhost:8000/metrics>
- MCP endpoint: `http://localhost:8000/mcp`

### Include local AI with Ollama

```bash
docker compose --profile ai up --build -d
```

The `ollama-pull` service downloads `${OLLAMA_MODEL:-qwen3:4b}` once and stores it in the
`ollama-data` volume. Model downloads can take time depending on the selected model and network.
Check progress with:

```bash
docker compose logs -f ollama ollama-pull
```

Select another tool-capable model:

```bash
OLLAMA_MODEL=qwen3:8b docker compose --profile ai up --build -d
```

### Stop or reset

```bash
docker compose --profile ai down
# Delete databases and downloaded models as well:
docker compose --profile ai down -v
```

## Try the geospatial API

List published collections:

```bash
curl http://localhost:8000/collections
```

Return museums in Vienna's first district:

```bash
curl "http://localhost:8000/collections/places/items?category=museum&district=1&limit=20"
```

Find the three nearest places to St. Stephen's Cathedral:

```bash
curl "http://localhost:8000/api/nearest?collection_id=places&longitude=16.3731&latitude=48.2085&limit=3"
```

Request a Mapbox Vector Tile:

```bash
curl --output places.pbf \
  http://localhost:8000/collections/places/tiles/12/2234/1422.pbf
```

Ask Ollama to use PoGeo tools:

```bash
curl http://localhost:8000/api/chat \
  -H "Content-Type: application/json" \
  -d '{
    "message": "Show all museums in district 1 and summarize them",
    "map_context": {
      "bbox": [16.30, 48.17, 16.44, 48.27],
      "zoom": 12,
      "visible_collections": ["places"]
    }
  }'
```

## MCP

PoGeo uses the official Python MCP SDK and exposes a stateless Streamable HTTP server at:

```text
http://localhost:8000/mcp
```

Available tools:

| Tool | Purpose |
|---|---|
| `list_collections` | Discover approved geospatial collections. |
| `describe_collection` | Read geometry, CRS, and allowed properties. |
| `query_features` | Query GeoJSON by bounding box, exact matches or PostGIS CQL2. |
| `intersects` | Return pairs of intersecting PostGIS feature IDs. |
| `within_distance` | Join collections by geodesic distance in meters. |
| `aggregate` | Count or summarize a field, optionally grouped and filtered. |
| `find_nearest` | Perform PostGIS nearest-neighbour and radius searches. |

Resources:

```text
pogeo://catalog
pogeo://collections/{collection_id}
```

Run the included client example after starting PoGeo:

```bash
python -m pip install -e .
python examples/mcp_client.py
```

The MCP interface intentionally does **not** expose `execute_sql`.

## Catalog configuration

PoGeo publishes only entries declared in `config/collections.yaml`:

```yaml
collections:
  - id: places
    title: Vienna Places
    schema: pogeo
    table: places
    id_column: id
    geometry_column: geom
    geometry_type: Point
    srid: 4326
    properties:
      - name
      - category
      - district
      - description
    default_limit: 100
    max_limit: 1000
```

Schema, table, geometry, ID, and property names are validated as PostgreSQL identifiers. Filters
are accepted only for properties in this file. User and model values are always sent as query
parameters.

## Configuration

All settings use the `POGEO_` environment prefix.

| Variable | Default | Description |
|---|---|---|
| `POGEO_DATABASE_URL` | local PostgreSQL URL | Async PostgreSQL connection string. |
| `POGEO_CATALOG_PATH` | `config/collections.yaml` | Published collection catalog. |
| `POGEO_WEB_PATH` | `web` | Static demonstration application. |
| `POGEO_OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama server URL. |
| `POGEO_OLLAMA_MODEL` | `qwen3:4b` | Tool-capable model used for chat. |
| `POGEO_OLLAMA_TIMEOUT_SECONDS` | `180` | AI request timeout. |
| `POGEO_MAX_FEATURES` | `1000` | Global maximum features per query. |
| `POGEO_MAX_TOOL_ITERATIONS` | `5` | Maximum tool calls in one chat request. |
| `POGEO_CORS_ORIGINS` | `http://localhost:8000` | Comma-separated allowed origins. |

Copy `.env.example` to `.env` for local customization.

## API surface

```text
GET  /health
GET  /ready
GET  /metrics
GET  /api/ai/status
POST /api/chat

GET  /api/ogc
GET  /conformance
GET  /collections
GET  /collections/{collectionId}
GET  /collections/{collectionId}/items
GET  /collections/{collectionId}/items/{featureId}
GET  /collections/{collectionId}/tiles/{z}/{x}/{y}.pbf
GET  /collections/{collectionId}/tiles
GET  /collections/{collectionId}/tiles/WebMercatorQuad
GET  /collections/{collectionId}/tiles/WebMercatorQuad/{tileMatrix}/{tileRow}/{tileCol}
GET  /tileMatrixSets/WebMercatorQuad
GET  /collections/{collectionId}/style.json
GET  /api/nearest
POST /api/intersects
POST /api/within-distance
POST /api/aggregate

POST /api/changes
GET  /api/changes/{id}
POST /api/changes/{id}/decision

POST /mcp
```

See [PostGIS queries, tiles and deployment](docs/postgis.md) for examples, OGC test coverage
and configuration. Open [Vector map](http://localhost:8000/static/vector.html) on the running
demo to explore the Vienna data with MapLibre.

## Development

Python 3.12 or newer is required.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
make lint
make unit
```

Start the local services:

```bash
make up
# or with Ollama
make up-ai
```

Run the complete Docker integration suite and create `reports/test-report.html`:

```bash
make test
```

## Security model

PoGeo's safe default is read-only:

- Collections and properties are explicitly allowlisted.
- PostgreSQL identifiers are validated and quoted.
- Values are parameterized and never interpolated into SQL.
- Arbitrary SQL is unavailable through REST, MCP, and Ollama.
- Feature and AI iteration limits are enforced by the server.
- PostgreSQL statements have a timeout.
- The application container is non-root, read-only, and uses `no-new-privileges`.
- Ollama receives schemas and result payloads, not credentials.

The Compose stack is a local example. OAuth bearer validation and Redis caching are optional.
Authenticated deployments require a restricted database login. Writes require a separate
catalog allowlist and explicit approval by a second, human identity. Only the REST review
endpoints can apply changes.

See [SECURITY.md](SECURITY.md), [architecture](docs/architecture.md) and the
[configuration guide](docs/postgis.md).

## License

Copyright 2026 Vahid Tavakkoli.

Licensed under the [Apache License 2.0](LICENSE).

## Remote GeoJSON connectors

Add entries like these under the existing collections key in config/collections.yaml. Replace example hosts and field names with a trusted source. URLs belong to the operator-managed catalog. Clients select collection IDs.

```yaml
  - id: stations
    title: Stations
    provider: ogcapi
    items_url: https://maps.example.org/collections/stations/items
    properties: [name]
  - id: parks
    title: Parks
    provider: arcgis
    items_url: https://maps.example.org/arcgis/rest/services/Parks/FeatureServer/0/query
    id_column: OBJECTID
    properties: [name, category]
```

Use the existing collection items, query and nearest interfaces. Both adapters require WGS84 GeoJSON and support bounding boxes, bounded results and an output field allowlist. OGC API Features Core rejects offsets and property filters. ArcGIS requires GeoJSON support and a layer with pagination for offsets. Nearest ranking uses the first bounded candidate page and representative coordinates. It can miss closer features on subsequent pages. Direct item lookup and vector tiles remain PostGIS-only.
