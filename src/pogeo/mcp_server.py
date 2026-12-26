from __future__ import annotations

import json
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from pogeo.models import AggregateQuery, DistanceJoinQuery, FeatureQuery, JoinQuery, NearestQuery
from pogeo.runtime import get_runtime

mcp = FastMCP(
    name="PoGeo",
    instructions=(
        "Securely inspect and query the PostGIS collections published by PoGeo. "
        "Use list_collections before querying unfamiliar data. "
        "Raw SQL is intentionally unavailable."
    ),
    stateless_http=True,
    json_response=True,
    streamable_http_path="/",
)


@mcp.tool()
async def list_collections() -> list[dict[str, Any]]:
    """List every geospatial collection approved for querying."""
    return get_runtime().geo.list_collections()


@mcp.tool()
async def describe_collection(collection_id: str) -> dict[str, Any]:
    """Describe one collection, including geometry, CRS, and allowed properties."""
    return get_runtime().geo.describe_collection(collection_id)


@mcp.tool()
async def query_features(
    collection_id: str,
    bbox: list[float] | None = None,
    filters: dict[str, str | int | float | bool] | None = None,
    limit: int = 100,
    offset: int = 0,
    filter: str | dict[str, Any] | None = None,
    filter_lang: Literal["cql2-text", "cql2-json"] = "cql2-text",
) -> dict[str, Any]:
    """Query approved features using a bounding box and exact-match or PostGIS CQL2 filters."""
    request = FeatureQuery(
        collection_id=collection_id,
        bbox=bbox,
        filters=filters or {},
        limit=limit,
        offset=offset,
        filter=filter,
        filter_lang=filter_lang,
    )
    return await get_runtime().geo.query_features(request)


@mcp.tool()
async def find_nearest(
    collection_id: str,
    longitude: float,
    latitude: float,
    category: str | None = None,
    radius_meters: float | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """Find the nearest approved features to a WGS84 coordinate."""
    request = NearestQuery(
        collection_id=collection_id,
        longitude=longitude,
        latitude=latitude,
        category=category,
        radius_meters=radius_meters,
        limit=limit,
    )
    return await get_runtime().geo.find_nearest(request)


@mcp.resource("pogeo://catalog")
async def catalog_resource() -> str:
    """Return the complete public PoGeo catalog as JSON."""
    return json.dumps(get_runtime().geo.list_collections(), ensure_ascii=False, indent=2)


@mcp.resource("pogeo://collections/{collection_id}")
async def collection_resource(collection_id: str) -> str:
    """Return one public collection definition as JSON."""
    return json.dumps(
        get_runtime().geo.describe_collection(collection_id),
        ensure_ascii=False,
        indent=2,
    )


@mcp.prompt()
def analyze_area(question: str, longitude: float, latitude: float) -> str:
    """Create a safe prompt for analysing an area around a coordinate."""
    return (
        f"Answer this geospatial question: {question}\n"
        f"Reference coordinate: longitude={longitude}, latitude={latitude}.\n"
        "List collections first, use only PoGeo tools, and cite returned feature counts."
    )


@mcp.tool()
async def intersects(
    collection_id: str, other_collection_id: str, limit: int = 100
) -> dict[str, Any]:
    """Return pairs of intersecting PostGIS feature IDs."""
    return await get_runtime().geo.analyze(
        JoinQuery(collection_id=collection_id, other_collection_id=other_collection_id, limit=limit)
    )


@mcp.tool()
async def within_distance(
    collection_id: str, other_collection_id: str, distance_meters: float, limit: int = 100
) -> dict[str, Any]:
    """Join PostGIS features within the given geodesic distance."""
    return await get_runtime().geo.analyze(
        DistanceJoinQuery(
            collection_id=collection_id,
            other_collection_id=other_collection_id,
            limit=limit,
            distance_meters=distance_meters,
        )
    )


@mcp.tool()
async def aggregate(
    collection_id: str,
    operation: Literal["count", "sum", "avg", "min", "max"] = "count",
    field: str | None = None,
    group_by: str | None = None,
    limit: int = 100,
    filter: str | dict[str, Any] | None = None,
    filter_lang: Literal["cql2-text", "cql2-json"] = "cql2-text",
) -> dict[str, Any]:
    """Aggregate a PostGIS field, optionally grouped and filtered."""
    return await get_runtime().geo.analyze(
        AggregateQuery(
            collection_id=collection_id,
            operation=operation,
            field=field,
            group_by=group_by,
            limit=limit,
            filter=filter,
            filter_lang=filter_lang,
        )
    )
