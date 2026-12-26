"""Signed bearer integration, including the mounted MCP transport and a real RLS role."""

import asyncio
import os
import time
from uuid import uuid4

import asyncpg
import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pogeo.api import router
from pogeo.auth import BearerAuth, principal
from pogeo.catalog import Catalog, CollectionDefinition
from pogeo.config import Settings
from pogeo.database import Database
from pogeo.geospatial import GeoService
from pogeo.mcp_server import mcp
from pogeo.runtime import Runtime, set_runtime


@pytest.fixture
def protected(monkeypatch):
    issuer = "https://login.example.org"
    settings = Settings(
        _env_file=None,
        oidc_issuer=issuer,
        oidc_audience="pogeo-api",
        oidc_jwks_url=issuer + "/keys",
        writes_enabled=True,
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    jwk["kid"] = "test"
    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", lambda self: {"keys": [jwk]})
    app = FastAPI()
    app.include_router(router)
    app.mount("/mcp", mcp.streamable_http_app())
    app.add_middleware(BearerAuth, settings=settings)

    @app.get("/who")
    async def who():
        return principal.get()

    def headers(sub="alice", tenant_id="A", **extra):
        claims = {
            "iss": issuer,
            "aud": "pogeo-api",
            "exp": int(time.time()) + 600,
            "sub": sub,
            "tenant_id": tenant_id,
            "scope": "pogeo:read pogeo:propose pogeo:approve",
            "pogeo_human": True,
            **extra,
        }
        token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})
        return {"Authorization": f"Bearer {token}"}

    return app, settings, headers


def test_fail_closed_and_scoped(protected):
    app, _, headers = protected
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    for path in ("/collections", "/mcp/", "/api/performance"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=headers(exp=0)).status_code == 401
        assert client.get(path, headers=headers(aud="other")).status_code == 401
        assert client.get(path, headers=headers(iss="other")).status_code == 401
        assert client.get(path, headers=headers(scope="other")).status_code == 403
    response = client.get("/who", headers={**headers(), "X-Tenant-Id": "other"})
    assert response.json()["tenant"] == "A" and response.json()["subject"] == "alice"
    assert response.headers["cache-control"] == "private, no-store"
    with pytest.raises(ValueError):
        Settings(_env_file=None, writes_enabled=True)
    with pytest.raises(ValueError):
        Settings(_env_file=None, oidc_audience="test")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_tenant_isolation_and_atomic_review(protected):
    dsn = os.environ.get("POGEO_TEST_DATABASE_URL")
    url = os.environ.get("POGEO_TEST_REDIS_URL")
    if not dsn or not url:
        pytest.skip("Set dedicated test database and Redis URLs")
    app, settings, headers = protected
    tag = "test_" + uuid4().hex
    db = Database(dsn, min_size=1, max_size=2)
    admin = await asyncpg.connect(dsn)
    # Isolated fixture. Only the test administrator can create this temporary role.
    await admin.execute(
        f"""
        CREATE ROLE {tag} NOLOGIN;
        CREATE TABLE pogeo.{tag}(id bigint PRIMARY KEY, tenant text, name text,
            geom geometry(Point,4326));
        INSERT INTO pogeo.{tag} VALUES
            (1,'A','old',ST_SetSRID(ST_Point(16,48),4326)),
            (2,'B','private',ST_SetSRID(ST_Point(16,48),4326));
        ALTER TABLE pogeo.{tag} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY tenant_only ON pogeo.{tag}
            USING (tenant=current_setting('pogeo.tenant_id',true)
                AND current_setting('pogeo.subject',true)<>''
                AND current_setting('pogeo.scopes',true) LIKE '%pogeo:read%');
        GRANT USAGE ON SCHEMA pogeo TO {tag};
        GRANT SELECT,UPDATE(name) ON pogeo.{tag} TO {tag};
        GRANT SELECT,INSERT ON pogeo.proposals,pogeo.decisions TO {tag};
        GRANT SELECT,UPDATE(version) ON pogeo.cache_revision TO {tag};
    """  # noqa: S608
    )

    async def setup(conn):
        await conn.execute(f"SET ROLE {tag}")

    db._pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2, setup=setup)
    catalog = Catalog(
        [
            CollectionDefinition(
                id=tag,
                title="Test",
                schema="pogeo",
                table=tag,
                properties=["name"],
                writable_properties=["name"],
            )
        ]
    )
    geo = GeoService(db, catalog, 100, redis_url=url, namespace=tag, writes_enabled=True)
    set_runtime(Runtime(settings, catalog, db, geo))
    try:
        async with (
            mcp.session_manager.run(),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000"
            ) as client,
        ):
            author = headers()
            reviewer = headers("reviewer")
            other = headers("reviewer", "B")

            async def read(h):
                r = await client.get(f"/collections/{tag}/items", headers=h)
                return r.json()["features"][0]["properties"]["name"]

            assert await asyncio.gather(read(author), read(other)) == ["old", "private"]
            assert await read(author) == "old" and geo.cache.hits["result"] == 1
            assert await db.fetchval("SELECT current_setting('pogeo.tenant_id')") == ""
            rpc = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "query_features", "arguments": {"collection_id": tag}},
            }
            rpc_headers = {**other, "Accept": "application/json, text/event-stream"}
            resp = await client.post("/mcp/", headers=rpc_headers, json=rpc)
            assert resp.status_code == 200 and "private" in resp.text
            assert geo.cache.hits["result"] == 2
            tile = f"/collections/{tag}/tiles/0/0/0.pbf"
            for h, value, cache in [
                (author, b"old", "MISS"),
                (author, b"old", "HIT"),
                (other, b"private", "MISS"),
            ]:
                r = await client.get(tile, headers=h)
                assert r.headers["x-pogeo-cache"] == cache and value in r.content

            change = {
                "collection_id": tag,
                "feature_id": 1,
                "changes": {"name": "updated"},
                "reason": "correct name",
            }

            async def proposal():
                res = await client.post("/api/changes", headers=author, json=change)
                assert res.status_code == 201
                path = "/api/changes/" + res.json()["id"]
                doc = (await client.get(path, headers=reviewer)).json()
                assert doc["payload"]["before"] == {"name": "old"}
                return path, {"decision": "approve", "reason": "verified", "digest": doc["digest"]}

            path, decision = await proposal()
            second, stale = await proposal()
            rejected, no = await proposal()
            assert await read(author) == "old"
            assert (await client.get(path, headers=other)).status_code == 404

            async def decide(h, body, endpoint=path):
                res = await client.post(endpoint + "/decision", headers=h, json=body)
                return res.status_code

            assert await decide(author, decision) == 403
            assert await decide(headers("bot", pogeo_human=False), decision) == 403
            assert await decide(reviewer, {**decision, "digest": "0" * 64}) == 409
            assert await decide(reviewer, {**no, "decision": "reject"}, rejected) == 200
            assert await decide(reviewer, no, rejected) == 409
            assert await read(author) == "old"
            outcomes = await asyncio.gather(decide(reviewer, decision), decide(reviewer, decision))
            assert sorted(outcomes) == [200, 409]
            assert await decide(reviewer, stale, second) == 409
            assert (await client.get(second, headers=reviewer)).json()["decision"] is None
            assert (await client.get(path, headers=reviewer)).json()["reviewer"] == "reviewer"
            assert await read(author) == "updated"
            assert b"updated" in (await client.get(tile, headers=author)).content
    finally:
        set_runtime(None)
        await geo.close()
        await db.close()
        await admin.execute(f"DROP OWNED BY {tag}; DROP ROLE {tag}; DROP TABLE pogeo.{tag}")
        await admin.close()
