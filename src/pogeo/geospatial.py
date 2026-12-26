from __future__ import annotations

import json
from typing import Any

import orjson
from fastapi.encoders import jsonable_encoder

from pogeo.cache import QueryCache
from pogeo.catalog import Catalog, CollectionDefinition
from pogeo.database import Database
from pogeo.models import AggregateQuery, FeatureQuery, JoinQuery, NearestQuery
from pogeo.sql import PreparedQuery, SQLBuilder
from pogeo.wfs import WFSClient


def _decode_geometry(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, str):
        decoded: dict[str, Any] = json.loads(value)
        return decoded
    return dict(value)


def _row_to_feature(
    row: Any,
    collection: CollectionDefinition,
    *,
    include_distance: bool = False,
) -> dict[str, Any]:
    properties = {name: row[name] for name in collection.properties}
    if include_distance:
        properties["distance_meters"] = round(float(row["distance_meters"]), 2)
    return {
        "type": "Feature",
        "id": row[collection.id_column],
        "geometry": _decode_geometry(row["geometry"]),
        "properties": properties,
    }


class GeoService:
    def __init__(
        self,
        database: Database,
        catalog: Catalog,
        max_features: int,
        *,
        tile_cache_max_items: int = 2048,
        tile_cache_ttl_seconds: float = 300.0,
        redis_url: str = "",
        namespace: str = "pogeo",
        issuer: str = "",
        result_ttl: float = 30,
        writes_enabled: bool = False,
        wfs_timeout_seconds: float = 30.0,
    ) -> None:
        self.database = database
        self.catalog = catalog
        self.max_features = max_features
        self.wfs = WFSClient(max_features=max_features, timeout_seconds=wfs_timeout_seconds)
        self.cache = QueryCache(
            redis_url,
            namespace,
            catalog,
            issuer,
            tile_cache_max_items,
            tile_cache_ttl_seconds,
            result_ttl,
        )
        self.writes_enabled = writes_enabled
        self._collection_documents = tuple(
            {
                "id": item.id,
                "title": item.title,
                "description": item.description,
                "provider": item.provider,
                "itemType": "feature",
                "crs": [f"http://www.opengis.net/def/crs/EPSG/0/{item.srid}"],
                "geometryType": item.geometry_type,
                "properties": list(item.properties),
            }
            for item in self.catalog.list()
        )
        self._collection_descriptions = {
            item.id: {
                "id": item.id,
                "title": item.title,
                "description": item.description,
                "provider": item.provider,
                "schema": item.schema_name,
                "table": item.table,
                "idColumn": item.id_column,
                "geometryColumn": item.geometry_column,
                "geographyColumn": item.geography_column,
                "geometryType": item.geometry_type,
                "srid": item.srid,
                "properties": list(item.properties),
                "maxLimit": item.max_limit,
                "wfsTypeName": item.wfs_type_name,
                "wfsSrsName": item.wfs_srs_name if item.provider == "wfs" else None,
            }
            for item in self.catalog.list()
        }

    async def close(self) -> None:
        await self.wfs.close()
        await self.cache.close()

    async def _key(self, query: PreparedQuery) -> str:
        version = 0
        if self.writes_enabled:
            version = await self.database.fetchval(
                "SELECT version FROM pogeo.cache_revision WHERE singleton"
            )
            if version is None:
                raise RuntimeError("Missing PoGeo cache revision")
        return self.cache.key(query, version)

    async def _rows(self, query: PreparedQuery) -> list[dict[str, Any]]:
        if not self.cache.redis:
            return [dict(row) for row in await self.database.fetch(query.sql, *query.parameters)]
        key = await self._key(query)
        hit = await self.cache.get("result", key)
        if hit is not None:
            try:
                decoded: list[dict[str, Any]] = orjson.loads(hit)
                return decoded
            except orjson.JSONDecodeError:
                self.cache.errors += 1
        rows = await self.database.fetch(query.sql, *query.parameters)
        data: list[dict[str, Any]] = jsonable_encoder([dict(row) for row in rows])
        await self.cache.put("result", key, orjson.dumps(data))
        return data

    async def analyze(self, request: JoinQuery | AggregateQuery) -> dict[str, Any]:
        def local(name: str) -> CollectionDefinition:
            collection = self.catalog.get(name)
            if collection.provider != "postgis":
                raise ValueError("Spatial analysis requires PostGIS collections")
            return collection

        left = local(request.collection_id)
        if isinstance(request, JoinQuery):
            prepared = SQLBuilder.spatial_join(
                left, local(request.other_collection_id), request, self.max_features
            )
        else:
            prepared = SQLBuilder.aggregate(left, request, self.max_features)
        rows = await self._rows(prepared)
        return {"numberReturned": len(rows), "rows": rows}

    def list_collections(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._collection_documents]

    def describe_collection(self, collection_id: str) -> dict[str, Any]:
        self.catalog.get(collection_id)
        return dict(self._collection_descriptions[collection_id])

    async def query_features(self, request: FeatureQuery) -> dict[str, Any]:
        collection = self.catalog.get(request.collection_id)
        bounded = request.model_copy(update={"limit": min(request.limit, self.max_features)})
        if collection.provider != "postgis":
            if request.filter is not None:
                raise ValueError("CQL2 filters require a PostGIS collection")
            return await self.wfs.query_features(collection, bounded)

        prepared = SQLBuilder.feature_query(collection, bounded)
        rows = await self._rows(prepared)
        features = [_row_to_feature(row, collection) for row in rows]
        return {
            "type": "FeatureCollection",
            "numberReturned": len(features),
            "features": features,
        }

    async def get_feature(self, collection_id: str, feature_id: int) -> dict[str, Any] | None:
        collection = self.catalog.get(collection_id)
        if collection.provider != "postgis":
            raise ValueError("Direct item lookup is not supported for remote collections")
        prepared = SQLBuilder.item_query(collection, feature_id)
        rows = await self._rows(prepared)
        if not rows:
            return None
        return _row_to_feature(rows[0], collection)

    async def find_nearest(self, request: NearestQuery) -> dict[str, Any]:
        collection = self.catalog.get(request.collection_id)
        if collection.provider != "postgis":
            return await self.wfs.find_nearest(collection, request)

        prepared = SQLBuilder.nearest_query(collection, request)
        rows = await self._rows(prepared)
        features = [_row_to_feature(row, collection, include_distance=True) for row in rows]
        return {
            "type": "FeatureCollection",
            "numberReturned": len(features),
            "features": features,
        }

    async def vector_tile(self, collection_id: str, z: int, x: int, y: int) -> tuple[bytes, bool]:
        collection = self.catalog.get(collection_id)
        if collection.provider != "postgis":
            raise ValueError("Vector tiles are currently available only for PostGIS collections")
        prepared = SQLBuilder.tile_query(collection, z, x, y)
        cache_key = await self._key(prepared)
        cached = await self.cache.get("tile", cache_key)
        if cached is not None:
            return cached, True

        value = await self.database.fetchval(prepared.sql, *prepared.parameters)
        tile = bytes(value or b"")
        await self.cache.put("tile", cache_key, tile)
        return tile, False

    def performance_stats(self) -> dict[str, Any]:
        return {
            "tileCache": self.cache.stats("tile"),
            "resultCache": self.cache.stats("result"),
            "redisErrors": self.cache.errors,
            "providers": {
                "postgis": sum(item.provider == "postgis" for item in self.catalog.list()),
                "arcgis": sum(item.provider == "arcgis" for item in self.catalog.list()),
                "ogcapi": sum(item.provider == "ogcapi" for item in self.catalog.list()),
                "wfs": sum(item.provider == "wfs" for item in self.catalog.list()),
            },
        }
