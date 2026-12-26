"""OGC API Tiles, Part 1. The MVT payload is shared with the XYZ endpoint."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from pogeo.catalog import CollectionDefinition
from pogeo.runtime import get_runtime

router = APIRouter(tags=["Vector tiles"])
MVT = "application/vnd.mapbox-vector-tile"
REL = "http://www.opengis.net/def/rel/ogc/1.0/"
CRS = "http://www.opengis.net/def/crs/EPSG/0/3857"
TMS = "WebMercatorQuad"
URI = f"http://www.opengis.net/def/tilematrixset/OGC/1.0/{TMS}"
MAX_ZOOM = 22
CONFORMANCE = [
    f"http://www.opengis.net/spec/ogcapi-tiles-1/1.0/conf/{name}"
    for name in ("core", "tileset", "tilesets-list", "mvt")
]


def tiles_link(collection_id: str) -> dict[str, str]:
    return {
        "href": f"/collections/{collection_id}/tiles",
        "rel": REL + "tilesets-vector",
        "type": "application/json",
    }


def local(collection_id: str) -> CollectionDefinition:
    try:
        c = get_runtime().catalog.get(collection_id)
    except KeyError as exc:
        raise HTTPException(404, "Unknown collection") from exc
    if c.provider != "postgis":
        raise HTTPException(404, "No tiles for remote collections")
    return c


def summary(c: CollectionDefinition) -> dict[str, Any]:
    return {
        "title": c.title,
        "dataType": "vector",
        "crs": CRS,
        "tileMatrixSetURI": URI,
        "links": [
            {"rel": "self", "href": f"/collections/{c.id}/tiles/{TMS}", "type": "application/json"},
            {
                "rel": REL + "tiling-scheme",
                "href": f"/tileMatrixSets/{TMS}",
                "type": "application/json",
            },
        ],
    }


@router.get("/tileMatrixSets/WebMercatorQuad")
async def matrix_set() -> dict[str, Any]:
    edge = 20037508.342789244
    matrices = []
    for z in range(MAX_ZOOM + 1):
        size = 1 << z
        cell = 2 * edge / (size * 256)
        matrices.append(
            {
                "id": str(z),
                "scaleDenominator": cell / 0.00028,
                "cellSize": cell,
                "cornerOfOrigin": "topLeft",
                "pointOfOrigin": [-edge, edge],
                "tileWidth": 256,
                "tileHeight": 256,
                "matrixWidth": size,
                "matrixHeight": size,
            }
        )
    return {"id": TMS, "uri": URI, "crs": CRS, "orderedAxes": ["X", "Y"], "tileMatrices": matrices}


@router.get("/collections/{collection_id}/tiles")
async def tilesets(collection_id: str) -> dict[str, Any]:
    return {
        "tilesets": [summary(local(collection_id))],
        "links": [
            {
                "rel": "self",
                "href": f"/collections/{collection_id}/tiles",
                "type": "application/json",
            }
        ],
    }


@router.get("/collections/{collection_id}/tiles/WebMercatorQuad")
async def tileset(collection_id: str) -> dict[str, Any]:
    data = summary(local(collection_id))
    base = data["links"][0]["href"]
    data["links"].append(
        {
            "rel": "item",
            "href": base + "/{tileMatrix}/{tileRow}/{tileCol}",
            "type": MVT,
            "templated": True,
        }
    )
    data["tileMatrixSetLimits"] = [
        {
            "tileMatrix": str(z),
            "minTileRow": 0,
            "minTileCol": 0,
            "maxTileRow": 2**z - 1,
            "maxTileCol": 2**z - 1,
        }
        for z in range(MAX_ZOOM + 1)
    ]
    return data


@router.get("/collections/{collection_id}/style.json")
async def style(collection_id: str, request: Request) -> dict[str, Any]:
    c = local(collection_id)
    style = c.style
    url = str(request.base_url) + f"collections/{c.id}/tiles/{TMS}/" + "{z}/{y}/{x}"
    layers: list[dict[str, Any]] = []
    symbols: list[tuple[str, str, dict[str, Any]]] = [
        ("Polygon", "fill", {}),
        ("LineString", "line", {"line-width": style.width}),
        (
            "Point",
            "circle",
            {
                "circle-radius": style.radius,
                "circle-stroke-width": 2,
                "circle-stroke-color": "#ffffff",
            },
        ),
    ]
    for geometry, kind, paint in symbols:
        layers.append(
            {
                "id": kind,
                "type": kind,
                "source": "data",
                "source-layer": c.id,
                "filter": ["==", ["geometry-type"], geometry],
                "paint": {**paint, kind + "-color": style.color, kind + "-opacity": style.opacity},
            }
        )
    return {
        "version": 8,
        "name": c.title,
        "sources": {"data": {"type": "vector", "tiles": [url], "maxzoom": MAX_ZOOM}},
        "layers": layers,
    }
