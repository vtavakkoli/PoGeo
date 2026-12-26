# PoGeo architecture

PoGeo follows one rule: **REST, MCP, and Ollama must execute the same validated tools**.

```text
Browser / GIS client        MCP client                 Ollama
         |                      |                         |
         +---- FastAPI --------+----- FastMCP HTTP ------+
                                |
                         PoGeo Tool Registry
                                |
                     Pydantic validation + catalog
                                |
                     Parameterized SQL builder
                                |
                         PostgreSQL + PostGIS
```

## Trust boundaries

1. The catalog is an explicit allowlist of schemas, tables, geometry columns, and properties.
2. PostgreSQL identifiers only come from validated catalog entries.
3. User and model values are passed as PostgreSQL parameters.
4. Ollama receives tool schemas and result data, never database credentials.
5. PoGeo deliberately exposes no generic SQL execution tool.
6. Feature counts, query limits, database timeouts, and tile limits are enforced server-side.

## Main components

- `catalog.py`: validates publication metadata and PostgreSQL identifiers.
- `sql.py`: creates parameterized PostGIS statements.
- `geospatial.py`: converts database records into GeoJSON and vector tiles.
- `tools.py`: shared tool registry used by the AI layer.
- `mcp_server.py`: Streamable HTTP MCP tools and resources.
- `ollama.py`: bounded Ollama tool-calling loop.
- `api.py`: REST and OGC-style routes.
- `main.py`: application lifecycle, MCP mount, observability, and static UI.

## Identity and mutations

When configured, one ASGI bearer middleware protects both FastAPI and the mounted MCP app.
The stateless MCP transport inherits the request principal. Every pooled database operation
sets transaction-local identity fields. Redis keys include the same identity, the catalog,
query parameters and, for deployments with writes, a database revision. PostgreSQL commits
the revision alongside each approved update. Concurrent reads can fill only the old revision
if they began before a change.

The REST review router is separate from the read tools. It stores proposals, accepts a
single human decision and applies approved updates using the reviewed row version.
[Deployment and test guide](postgis.md)
