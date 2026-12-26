# PostGIS queries, tiles and deployment

## Query examples

With the seeded demo running, these two queries both return the Albertina.

```bash
url=http://localhost:8000
curl -G "$url/collections/places/items" \
  --data-urlencode "filter=category = 'museum' AND district = 1"
curl -G "$url/collections/places/items" --data-urlencode filter-lang=cql2-json \
  --data-urlencode 'filter={"op":"and","args":[{"op":"=","args":[{"property":"category"},"museum"]},{"op":"=","args":[{"property":"district"},1]}]}'
```

PoGeo implements a bounded subset of [CQL2](https://docs.ogc.org/is/21-065r2/21-065r2.html).
Use published properties or the ID on the left and typed scalar literals on the right.
Supported operators include `=`, `<>`, `<`, `>`, `<=`, `>=`, `LIKE`, `IN`, `BETWEEN`,
`IS NULL`, `AND`, `OR` and `NOT`. Spatial predicates accept the catalog geometry column
and a CRS84 point or bounding box, for example `S_INTERSECTS(geom, BBOX(16,48,17,49))`.
JSON uses `{"op":"s_intersects","args":[{"property":"geom"},{"type":"Point","coordinates":[16.3731,48.2085]}]}`.
Use doubled apostrophes inside text strings. The limit is 8,192 characters and 16 nested
operator levels below the root. Unsupported expressions and CQL2 on remote sources fail
validation. Bbox, exact filters and CQL2 are combined with AND.

```bash
curl "$url/api/intersects" --json '{"collection_id":"places","other_collection_id":"places"}'
curl "$url/api/within-distance" --json '{"collection_id":"places","other_collection_id":"places","distance_meters":500}'
curl "$url/api/aggregate" --json '{"collection_id":"places","group_by":"category","operation":"count","filter":"district <= 7"}'
```

All three operations return `numberReturned` and `rows`. Joins return ordered ID pairs
including self-matches. Distance is measured on geography in meters, up to 100,000.
Aggregation accepts `count`, `sum`, `avg`, `min` or `max`. Specify `field` for operations
other than count. The result limit caps groups or pairs, independently of input rows.
For MCP and Ollama use `intersects`, `within_distance` and `aggregate`. The JSON body and
tool parameter is `filter_lang`. Set it to `cql2-json` when passing a JSON filter object.

## Tiles and styles

Follow the collection's `tilesets-vector` link to its tilesets list. Follow `self` to
the tileset and use its templated `item` link. WebMercatorQuad uses EPSG 3857, levels 0
through 22 and matrix/row/column order. The existing XYZ route remains available.
A tile contains at most 10,000 candidate features. Empty tiles may contain zero bytes.

Edit the collection's `style` in `config/collections.yaml` and restart or rebuild the service.

```yaml
    style:
      color: "#b32561"
      radius: 8
      width: 3
      opacity: 0.94
```

The MapLibre v8 style is at `/collections/places/style.json`. The Vienna demo at
`/static/vector.html` loads MapLibre from unpkg and a switchable street layer from
OpenStreetMap. The color picker changes only the browser view. The demo has no login
flow. For a protected deployment, use an authenticated same-origin gateway that injects
the user's bearer token on PoGeo requests and validates the public host.

## OAuth and PostgreSQL RLS

The local demo allows anonymous reads. To protect the service set all three values and
point `POGEO_DATABASE_URL` to a restricted role. Replace these examples with your provider.

```dotenv
POGEO_OIDC_ISSUER=https://id.example.org/realms/maps
POGEO_OIDC_AUDIENCE=pogeo-api
POGEO_OIDC_JWKS_URL=https://id.example.org/realms/maps/protocol/openid-connect/certs
```

Send `Authorization: Bearer <access-token>` on every REST or MCP request. Use an RS256
JWT access token with a key ID, matching issuer and dedicated API audience, expiry,
subject, and space-separated `scope` containing `pogeo:read`. PoGeo checks signatures
against the configured HTTPS JWKS. Incomplete configuration fails startup. Only probes
at `/health` and `/ready` and CORS preflight remain public. Missing or invalid tokens
return 401. Missing permissions return 403. Clients acquire their tokens separately.

PoGeo sets `pogeo.subject`, `pogeo.tenant_id` and `pogeo.scopes` inside every PostgreSQL
transaction using verified claims. Missing identity values are empty strings. Do not
derive a tenant from a client header. The service rejects superusers and BYPASSRLS roles
when authentication is enabled. Choose a non-owner login and install policies yourself.
For a table with a text tenant column, a migration owner could use the following policy.

```sql
ALTER TABLE gis.assets ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_assets ON gis.assets TO pogeo_app
  USING (tenant_id = NULLIF(current_setting('pogeo.tenant_id', true), ''))
  WITH CHECK (tenant_id = NULLIF(current_setting('pogeo.tenant_id', true), ''));
GRANT USAGE ON SCHEMA gis TO pogeo_app;
GRANT SELECT ON gis.assets TO pogeo_app;
```

Review all existing policies and grants. Remote connectors do not use PostgreSQL policies.

## Redis

```bash
POGEO_REDIS_URL=redis://redis:6379/0 docker compose --profile cache up --build -d
```

Use a private Redis instance and unique `POGEO_CACHE_NAMESPACE` per deployment and
database. Use authenticated TLS for network deployments. With Redis, PostGIS result
rows expire after `POGEO_RESULT_CACHE_TTL_SECONDS` (30 by default) and tiles after
`POGEO_TILE_CACHE_TTL_SECONDS` (300). Errors bypass Redis. Without Redis the service
caches only tiles in process. Inspect `/api/performance` for hits, misses and errors.

Authenticated HTTP responses are private and marked no-store. Redis entries are divided
by identity, scopes, catalog and query. Use identical write settings on all replicas.
Approved edits advance the shared cache revision. Rotate the namespace on every replica
when changing access policies, external grants or database targets. Changes outside
PoGeo can otherwise remain cached until expiry.

## Review and apply an attribute update

1. Configure OAuth and tenant policies. Grant `pogeo:propose` to requesters and
   `pogeo:approve` to trusted tenant-wide reviewers, in addition to `pogeo:read`.
   Both need a signed `tenant_id`. Only issue the Boolean `pogeo_human: true` claim
   to interactive human reviewers. PoGeo relies on the issuer for this distinction.
2. Run [002_reviews.sql](../docker/postgis/init/002_reviews.sql) as migration owner for
   existing databases. New Compose volumes apply it at initialization. Keep ownership
   separate and grant the application only the following additional rights for this example.
3. Add `writable_properties: [description]` to the collection, set
   `POGEO_WRITES_ENABLED=true` on all replicas and restart. Use a table with a unique
   integer feature ID. Keep identifiers, geometry and tenant columns out of the allowlist.

```sql
GRANT USAGE ON SCHEMA pogeo TO pogeo_app;
GRANT SELECT, INSERT ON pogeo.proposals, pogeo.decisions TO pogeo_app;
GRANT SELECT, UPDATE(version) ON pogeo.cache_revision TO pogeo_app;
GRANT SELECT, UPDATE(description) ON pogeo.places TO pogeo_app;
```

A requester submits a change. Save the returned UUID.

```bash
curl "$url/api/changes" -H "Authorization: Bearer $REQUESTER_TOKEN" \
  --json '{"collection_id":"places","feature_id":3,"changes":{"description":"Art museum in Vienna."},"reason":"Correct description"}'
```

A different human reviewer retrieves the proposal, checks the original and proposed values,
then explicitly submits the displayed digest and a decision. Use `reject` to decline.

```bash
curl "$url/api/changes/$ID" -H "Authorization: Bearer $REVIEWER_TOKEN"
curl "$url/api/changes/$ID/decision" -H "Authorization: Bearer $REVIEWER_TOKEN" \
  --json '{"decision":"approve","digest":"<reviewed digest>","reason":"Checked source record"}'
```

A unique decision per proposal prevents replay. Approval checks the catalog and PostgreSQL
row version. A failed update rolls back the decision. Submit a new proposal after a stale
edit. The audit tables record the request, values, actors, reasons, timestamps and decision.
Protect these tables from modification and export them to protected storage as required.
Only REST exposes this workflow. Inserts, deletes and geometry edits are outside its scope.

## Verification

Run `make unit` for offline tests. Use an isolated Compose project and a fresh demo
database for integration tests. The security test creates a temporary role and table and
writes audit rows. Never point `POGEO_TEST_DATABASE_URL` at a production database.

```bash
sh scripts/tms-schemas.sh
POGEO_TMS_SCHEMAS=/reports/tms POGEO_REDIS_URL=redis://redis:6379/0 make test
```

The script verifies downloaded [OGC TMS 2.0 schemas](https://schemas.opengis.net/tms/2.0/json/)
against recorded hashes. Without the schema directory the HTTP and MVT checks still run.
[Tile tests](../tests/test_tiles_conformance.py) implement checks from
[OGC 20-057 Annex A](https://docs.ogc.org/is/20-057/20-057.html) A.1–A.9 and A.34.
These project tests do not confer OGC certification.
