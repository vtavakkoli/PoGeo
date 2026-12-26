from __future__ import annotations

import json
import math
import re
from html import unescape
from typing import Any

import httpx

from pogeo.catalog import CollectionDefinition
from pogeo.models import FeatureQuery, NearestQuery


class WFSUpstreamError(RuntimeError):
    """A configured WFS source returned an unusable response."""


def _cql_literal(value: str | int | float | bool) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + value.replace("'", "''") + "'"


def _representative_point(geometry: dict[str, Any] | None) -> tuple[float, float] | None:
    if not geometry:
        return None

    coordinates = geometry.get("coordinates")
    points: list[tuple[float, float]] = []

    def walk(value: Any) -> None:
        if (
            isinstance(value, list)
            and len(value) >= 2
            and isinstance(value[0], (int, float))
            and isinstance(value[1], (int, float))
        ):
            points.append((float(value[0]), float(value[1])))
            return
        if isinstance(value, list):
            for item in value:
                walk(item)

    walk(coordinates)
    if not points:
        return None
    return (
        sum(point[0] for point in points) / len(points),
        sum(point[1] for point in points) / len(points),
    )


def _haversine_meters(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    radius = 6_371_008.8
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _versioned_wfs_params(
    collection: CollectionDefinition,
    limit: int,
) -> dict[str, str | int]:
    is_wfs_2 = collection.wfs_version.startswith("2.")
    return {
        "service": "WFS",
        "request": "GetFeature",
        "version": collection.wfs_version,
        "typeNames" if is_wfs_2 else "typeName": collection.wfs_type_name or "",
        "srsName": collection.wfs_srs_name,
        "outputFormat": collection.wfs_output_format,
        "count" if is_wfs_2 else "maxFeatures": limit,
    }


def _bbox_param(collection: CollectionDefinition, bbox: list[float]) -> str:
    values = [str(value) for value in bbox]
    # WFS 1.1+ BBOX KVP accepts an explicit CRS. Supplying it avoids
    # ambiguous spatial filtering in services such as Vienna's GeoServer.
    if not collection.wfs_version.startswith("1.0"):
        values.append(collection.wfs_srs_name)
    return ",".join(values)


def _clean_error_text(value: str, *, limit: int = 500) -> str:
    cleaned = re.sub(r"\s+", " ", value).strip()
    return cleaned[:limit]


def _xml_exception_text(text: str) -> str | None:
    # Do not parse untrusted upstream XML. OGC exception documents have two
    # small text-bearing tags we care about, so bounded extraction is enough.
    pattern = re.compile(
        r"<(?:[A-Za-z_][\w.-]*:)?(?:ExceptionText|ServiceException)\b[^>]*>"
        r"(.*?)"
        r"</(?:[A-Za-z_][\w.-]*:)?(?:ExceptionText|ServiceException)>",
        flags=re.IGNORECASE | re.DOTALL,
    )
    messages: list[str] = []
    for match in pattern.finditer(text):
        without_tags = re.sub(r"<[^>]+>", " ", match.group(1))
        value = _clean_error_text(unescape(without_tags))
        if value:
            messages.append(value)
    if not messages:
        return None
    return _clean_error_text("; ".join(messages))


def _response_error_detail(response: httpx.Response) -> str | None:
    text = response.text[:8_000]
    if not text.strip():
        return None

    content_type = response.headers.get("content-type", "").lower()
    if "json" in content_type or text.lstrip().startswith(("{", "[")):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            pass
        else:
            if isinstance(payload, dict):
                for key in ("detail", "error", "message"):
                    value = payload.get(key)
                    if isinstance(value, str) and value.strip():
                        return _clean_error_text(value)

    if "xml" in content_type or text.lstrip().startswith("<"):
        xml_message = _xml_exception_text(text)
        if xml_message:
            return xml_message

    return _clean_error_text(text)


def _feature_endpoint(
    collection: CollectionDefinition, request: FeatureQuery, limit: int
) -> tuple[str, dict[str, str | int]]:
    bbox = request.bbox
    if bbox is not None and not all(math.isfinite(x) for x in bbox):
        raise ValueError("Bounding box must be finite")
    if any(isinstance(v, float) and not math.isfinite(v) for v in request.filters.values()):
        raise ValueError("Filter values must be finite")
    params: dict[str, str | int]
    if collection.provider == "ogcapi" and collection.items_url:
        # Core does not guarantee a property filter language or offset paging.
        if request.filters or request.offset:
            raise ValueError("OGC API Features Core supports bbox and limit only")
        params = {"limit": limit}
        if bbox:
            params["bbox"] = ",".join(map(str, bbox))
        return collection.items_url, params
    if collection.provider == "arcgis" and collection.items_url:
        # Only catalog-validated identifiers reach the server's SQL dialect.
        where = " AND ".join(
            f"{name}={_cql_literal(value)}" for name, value in sorted(request.filters.items())
        )
        params = {
            "f": "geojson",
            "outSR": 4326,
            "returnGeometry": "true",
            "outFields": ",".join(dict.fromkeys(collection.selectable_columns)),
            "where": where or "1=1",
            "resultRecordCount": limit,
        }
        if request.offset:
            params["resultOffset"] = request.offset
        if bbox:
            params.update(
                geometry=",".join(map(str, bbox)),
                geometryType="esriGeometryEnvelope",
                inSR=4326,
                spatialRel="esriSpatialRelIntersects",
            )
        return collection.items_url, params
    if collection.provider != "wfs" or collection.wfs_url is None:
        raise ValueError("A remote feature collection is required")
    params = _versioned_wfs_params(collection, limit)
    if request.offset:
        params["startIndex"] = request.offset
    if bbox is not None:
        params["bbox"] = _bbox_param(collection, bbox)
    if request.filters:
        params["CQL_FILTER"] = " AND ".join(
            f"{name}={_cql_literal(value)}" for name, value in sorted(request.filters.items())
        )
    return collection.wfs_url, params


class WFSClient:
    def __init__(
        self,
        max_features: int,
        *,
        timeout_seconds: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.max_features = max_features
        self._client = httpx.AsyncClient(
            timeout=timeout_seconds,
            follow_redirects=False,
            transport=transport,
            headers={
                "User-Agent": "PoGeo/0.2 feature provider",
                "Accept": "application/geo+json, application/json",
            },
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def query_features(
        self,
        collection: CollectionDefinition,
        request: FeatureQuery,
    ) -> dict[str, Any]:
        unknown_filters = set(request.filters) - set(collection.properties)
        if unknown_filters:
            names = ", ".join(sorted(unknown_filters))
            raise ValueError(f"Filters are not allowlisted for {collection.id!r}: {names}")

        limit = min(request.limit, collection.max_limit, self.max_features)
        url, params = _feature_endpoint(collection, request, limit)
        provider = collection.provider.upper()
        try:
            response = await self._client.get(url, params=params)
        except httpx.RequestError as exc:
            raise WFSUpstreamError(
                f"{provider} source for {collection.id!r} is unreachable"
            ) from exc

        if not response.is_success:
            detail = _response_error_detail(response)
            message = (
                f"{provider} source for {collection.id!r} returned HTTP {response.status_code}"
            )
            if detail:
                message += f": {detail}"
            raise WFSUpstreamError(message)

        try:
            payload = response.json()
        except ValueError as exc:
            detail = _response_error_detail(response)
            message = f"{provider} source for {collection.id!r} returned non-JSON content"
            if detail:
                message += f": {detail}"
            raise WFSUpstreamError(message) from exc

        if (
            not isinstance(payload, dict)
            or payload.get("type") != "FeatureCollection"
            or not isinstance(payload.get("features"), list)
        ):
            detail = _response_error_detail(response)
            message = (
                f"{provider} source for {collection.id!r} "
                "did not return a GeoJSON FeatureCollection"
            )
            if detail:
                message += f": {detail}"
            raise WFSUpstreamError(message)

        for item in payload["features"][:limit]:
            if (
                not isinstance(item, dict)
                or item.get("type") != "Feature"
                or (
                    not isinstance(item.get("properties", {}), dict)
                    and item.get("properties") is not None
                )
                or (item.get("geometry") is not None and not isinstance(item["geometry"], dict))
            ):
                raise WFSUpstreamError(f"{provider} returned an invalid GeoJSON feature")
        features = [
            self._normalize_feature(item, collection) for item in payload["features"][:limit]
        ]
        return {
            "type": "FeatureCollection",
            "numberReturned": len(features),
            "features": features,
        }

    async def find_nearest(
        self,
        collection: CollectionDefinition,
        request: NearestQuery,
    ) -> dict[str, Any]:
        search_radius = request.radius_meters or collection.wfs_nearest_radius_meters
        latitude_delta = search_radius / 110_540
        longitude_scale = max(math.cos(math.radians(request.latitude)), 0.05)
        longitude_delta = search_radius / (111_320 * longitude_scale)
        bbox = [
            request.longitude - longitude_delta,
            request.latitude - latitude_delta,
            request.longitude + longitude_delta,
            request.latitude + latitude_delta,
        ]

        filters: dict[str, str | int | float | bool] = {}
        if request.category is not None:
            if "category" not in collection.properties:
                raise ValueError(
                    f"Collection {collection.id!r} does not expose a category property"
                )
            filters["category"] = request.category

        candidate_limit = min(
            collection.max_limit,
            self.max_features,
            max(request.limit * 50, 500),
        )
        candidates = await self.query_features(
            collection,
            FeatureQuery(
                collection_id=collection.id,
                bbox=bbox,
                filters=filters,
                limit=candidate_limit,
            ),
        )

        ranked: list[tuple[float, dict[str, Any]]] = []
        for feature in candidates["features"]:
            point = _representative_point(feature.get("geometry"))
            if point is None:
                continue
            distance = _haversine_meters(
                request.longitude,
                request.latitude,
                point[0],
                point[1],
            )
            if request.radius_meters is not None and distance > request.radius_meters:
                continue
            properties = dict(feature.get("properties") or {})
            properties["distance_meters"] = round(distance, 2)
            ranked.append((distance, {**feature, "properties": properties}))

        ranked.sort(key=lambda item: item[0])
        features = [feature for _, feature in ranked[: request.limit]]
        return {
            "type": "FeatureCollection",
            "numberReturned": len(features),
            "features": features,
        }

    @staticmethod
    def _normalize_feature(
        feature: dict[str, Any],
        collection: CollectionDefinition,
    ) -> dict[str, Any]:
        source_properties = feature.get("properties") or {}
        properties = {
            name: source_properties[name]
            for name in collection.properties
            if name in source_properties
        }
        return {
            "type": "Feature",
            "id": feature.get("id", source_properties.get(collection.id_column)),
            "geometry": feature.get("geometry"),
            "properties": properties,
        }
