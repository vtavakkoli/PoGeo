from __future__ import annotations

import os

import httpx
import pytest

BASE_URL = os.getenv("POGEO_TEST_BASE_URL")
pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def base_url() -> str:
    if not BASE_URL:
        pytest.skip("POGEO_TEST_BASE_URL is not configured")
    return BASE_URL


def test_health_and_readiness(base_url: str) -> None:
    with httpx.Client(base_url=base_url, timeout=20) as client:
        assert client.get("/health").json()["status"] == "ok"
        assert client.get("/ready").json()["status"] == "ready"


def test_collection_discovery_and_geojson(base_url: str) -> None:
    with httpx.Client(base_url=base_url, timeout=20) as client:
        catalog = client.get("/collections")
        assert catalog.status_code == 200
        assert catalog.json()["collections"][0]["id"] == "places"

        response = client.get(
            "/collections/places/items",
            params={"category": "museum", "limit": 20},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["type"] == "FeatureCollection"
        assert payload["numberReturned"] >= 3
        assert all(item["properties"]["category"] == "museum" for item in payload["features"])


def test_nearest_spatial_query(base_url: str) -> None:
    with httpx.Client(base_url=base_url, timeout=20) as client:
        response = client.get(
            "/api/nearest",
            params={
                "collection_id": "places",
                "longitude": 16.3731,
                "latitude": 48.2085,
                "limit": 3,
            },
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["numberReturned"] == 3
        distances = [item["properties"]["distance_meters"] for item in payload["features"]]
        assert distances == sorted(distances)


def test_vector_tile_cache_and_conditional_get(base_url: str) -> None:
    path = "/collections/places/tiles/12/2234/1422.pbf"
    with httpx.Client(base_url=base_url, timeout=20) as client:
        first = client.get(path)
        assert first.status_code == 200
        assert first.headers["content-type"].startswith("application/vnd.mapbox-vector-tile")
        assert first.headers["x-pogeo-cache"] == "MISS"
        etag = first.headers["etag"]

        second = client.get(path)
        assert second.status_code == 200
        assert second.headers["x-pogeo-cache"] == "HIT"

        not_modified = client.get(path, headers={"If-None-Match": etag})
        assert not_modified.status_code == 304

        stats = client.get("/api/performance").json()["tileCache"]
        assert stats["hits"] >= 2
        assert stats["misses"] >= 1


def test_cql_joins_aggregation_and_styles(base_url):
    with httpx.Client(base_url=base_url) as client:
        path = "/collections/places/items"
        first = client.get(path, params={"filter": "district=1 AND category='museum'"}).json()
        assert [f["properties"]["name"] for f in first["features"]] == ["Albertina"]
        params = {
            "filter-lang": "cql2-json",
            "filter": '{"op":"=","args":[{"property":"district"},1]}',
            "category": "museum",
        }
        assert first == client.get(path, params=params).json()
        assert client.get(path, params={"filter": "district='a'"}).status_code == 422
        assert client.get(path, params={"filter": "hidden=1"}).status_code == 422
        pair = {"collection_id": "places", "other_collection_id": "places"}
        hits = client.post("/api/intersects", json=pair).json()
        assert hits["numberReturned"] == 15
        assert all(r["left_id"] == r["right_id"] for r in hits["rows"])
        near = client.post("/api/within-distance", json={**pair, "distance_meters": 1000}).json()
        assert near["numberReturned"] > 15
        result = client.post(
            "/api/aggregate",
            json={
                "collection_id": "places",
                "filter": "category = 'museum'",
                "group_by": "category",
            },
        ).json()
        assert result["rows"] == [{"group_key": "museum", "value": 3}]
        style = client.get("/collections/places/style.json").json()
        assert style["sources"]["data"]["tiles"][0].endswith("/{z}/{y}/{x}")
        assert style["layers"][-1]["paint"]["circle-color"] == "#b32561"
        assert (
            client.post(
                "/api/changes",
                json={
                    "collection_id": "places",
                    "feature_id": 1,
                    "changes": {"name": "x"},
                    "reason": "test",
                },
            ).status_code
            == 404
        )


def test_intersects_literal(base_url):
    with httpx.Client(base_url=base_url) as client:
        path = "/collections/places/items"
        result = client.get(path, params={"filter": "S_INTERSECTS(geom, POINT(16.3731 48.2085))"})
        assert result.json()["numberReturned"] == 1
        doc = '{"op":"s_intersects","args":[{"property":"geom"},{"bbox":[16,48,17,49]}]}'
        result = client.get(path, params={"filter": doc, "filter-lang": "cql2-json"})
        assert result.json()["numberReturned"] == 15
