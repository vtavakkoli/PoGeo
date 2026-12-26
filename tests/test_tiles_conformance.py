"""OGC 20-057 Annex A tests against the seeded HTTP service."""

import json
import os
from pathlib import Path

import httpx
import jsonschema
import mapbox_vector_tile
import pytest
from morecantile import tms
from morecantile.models import TileMatrixSet
from referencing import Registry, Resource

pytestmark = pytest.mark.integration
REL = "http://www.opengis.net/def/rel/ogc/1.0/"
MVT = "application/vnd.mapbox-vector-tile"


@pytest.fixture(scope="module")
def client():
    url = os.getenv("POGEO_TEST_BASE_URL")
    if not url:
        pytest.skip("Set POGEO_TEST_BASE_URL to a seeded instance")
    with httpx.Client(base_url=url, timeout=10) as client:
        yield client


def link(doc, rel):
    return next(x for x in doc["links"] if x["rel"] == rel)


def validate_schema(name, document):
    # The CI conformance job provides a local copy of the official TMS 2.0 schema set.
    root = os.getenv("POGEO_TMS_SCHEMAS")
    if not root:
        return
    registry = Registry().with_resources(
        (p.name, Resource.from_contents(json.loads(p.read_bytes())))
        for p in Path(root).glob("*.json")
    )
    schema = json.loads((Path(root) / name).read_bytes())
    jsonschema.Draft201909Validator(schema, registry=registry).validate(document)


def test_a1_declaration(client):
    doc = client.get("/conformance").json()
    jsonschema.validate(
        doc,
        {
            "type": "object",
            "required": ["conformsTo"],
            "properties": {"conformsTo": {"type": "array", "items": {"type": "string"}}},
        },
    )
    for cls in ["core", "tileset", "tilesets-list", "mvt"]:
        assert f"http://www.opengis.net/spec/ogcapi-tiles-1/1.0/conf/{cls}" in doc["conformsTo"]


def test_a2_to_a6_a8_a9_a34_discovery_and_mvt(client):
    collection = client.get("/collections/places").json()
    url = link(collection, REL + "tilesets-vector")["href"]
    assert url == "/collections/places/tiles"
    listing = client.get(url, headers={"Accept": "application/json"})
    assert listing.headers["content-type"].startswith("application/json")
    summary = listing.json()["tilesets"][0]
    validate_schema("tileSet.json", summary)
    assert summary["dataType"] == "vector"
    assert summary["crs"] == "http://www.opengis.net/def/crs/EPSG/0/3857"
    assert summary["tileMatrixSetURI"] == tms.get("WebMercatorQuad").uri
    path = link(summary, "self")["href"]
    assert path == url + "/WebMercatorQuad"
    response = client.get(path, headers={"Accept": "application/json"})
    assert response.headers["content-type"].startswith("application/json")
    doc = response.json()
    validate_schema("tileSet.json", doc)
    scheme = link(doc, REL + "tiling-scheme")
    assert scheme == link(summary, REL + "tiling-scheme")
    definition = client.get(scheme["href"]).json()
    validate_schema("tileMatrixSet.json", definition)
    grid = TileMatrixSet.model_validate(definition)
    assert grid.id == "WebMercatorQuad" and grid.maxzoom == 22
    item = link(doc, "item")
    assert item["templated"] is True and item["type"] == MVT
    assert item["href"].endswith("/{tileMatrix}/{tileRow}/{tileCol}")
    routes = client.get("/openapi.json").json()["paths"]
    operation = routes[item["href"].replace("places", "{collection_id}")]["get"]
    params = {p["name"]: p["schema"]["type"] for p in operation["parameters"] if p["required"]}
    assert params["tileMatrix"] == "string" and params["tileRow"] == params["tileCol"] == "integer"
    lon, lat = 16.3731, 48.2085
    x, y, z = grid.tile(lon, lat, 12)
    tile = client.get(
        item["href"].format(tileMatrix=z, tileRow=y, tileCol=x), headers={"Accept": MVT}
    )
    assert tile.status_code == 200 and tile.headers["content-type"] == MVT
    assert tile.content == client.get(f"{url}/{z}/{x}/{y}.pbf").content
    layer = mapbox_vector_tile.decode(tile.content, default_options={"y_coord_down": True})[
        "places"
    ]
    f = next(f for f in layer["features"] if f["properties"]["name"] == "St. Stephen's Cathedral")
    assert f["geometry"]["type"] == "Point"
    px, py = grid.xy(lon, lat)
    left, bottom, right, top = grid.xy_bounds(x, y, z)
    expected = [
        (px - left) / (right - left) * layer["extent"],
        (top - py) / (top - bottom) * layer["extent"],
    ]
    assert f["geometry"]["coordinates"] == pytest.approx(expected, abs=1)


def test_a7_errors_and_empty_tile(client):
    root = "/collections/places/tiles/WebMercatorQuad"
    for suffix in ("23/0/0", "abc/0/0", "1/-1/0", "1/1/2", "1/2/0"):
        assert client.get(root + "/" + suffix).status_code in (400, 404)
    blank = client.get(root + "/12/0/0")
    assert blank.status_code in (200, 204) and blank.content == b""
