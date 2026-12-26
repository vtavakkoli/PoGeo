from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pogeo.catalog import CollectionDefinition, quote_identifier
from pogeo.cql import predicate
from pogeo.models import AggregateQuery, DistanceJoinQuery, FeatureQuery, JoinQuery, NearestQuery


@dataclass(frozen=True)
class PreparedQuery:
    sql: str
    parameters: tuple[Any, ...]


class SQLBuilder:
    @staticmethod
    def feature_query(collection: CollectionDefinition, request: FeatureQuery) -> PreparedQuery:
        limit = min(request.limit, collection.max_limit)
        selected = ",\n                ".join(
            f"t.{quote_identifier(column)}" for column in collection.selectable_columns
        )
        conditions: list[str] = []
        parameters: list[Any] = []

        if request.bbox is not None:
            parameters.extend(request.bbox)
            base = len(parameters) - 3
            conditions.append(
                "ST_Intersects("
                f"t.{quote_identifier(collection.geometry_column)}, "
                "ST_Transform("
                f"ST_MakeEnvelope(${base}, ${base + 1}, ${base + 2}, ${base + 3}, 4326), "
                f"{collection.srid}"
                ")"
                ")"
            )

        allowed_filters = set(collection.properties)
        for key, value in sorted(request.filters.items()):
            if key not in allowed_filters:
                raise ValueError(f"Filtering by {key!r} is not allowed")
            parameters.append(value)
            conditions.append(f"t.{quote_identifier(key)} = ${len(parameters)}")

        if request.filter is not None:
            conditions.append(
                predicate(collection, request.filter, request.filter_lang, parameters)
            )
        where_clause = " AND ".join(conditions) if conditions else "TRUE"
        parameters.extend([limit, request.offset])
        limit_parameter = len(parameters) - 1
        offset_parameter = len(parameters)

        sql = f"""
            SELECT
                {selected},
                ST_AsGeoJSON(
                    ST_Transform(t.{quote_identifier(collection.geometry_column)}, 4326),
                    6
                )::jsonb AS geometry
            FROM {collection.qualified_table} AS t
            WHERE {where_clause}
            ORDER BY t.{quote_identifier(collection.id_column)}
            LIMIT ${limit_parameter}
            OFFSET ${offset_parameter}
        """.strip()
        return PreparedQuery(sql=sql, parameters=tuple(parameters))

    @staticmethod
    def item_query(collection: CollectionDefinition, feature_id: int) -> PreparedQuery:
        selected = ",\n                ".join(
            f"t.{quote_identifier(column)}" for column in collection.selectable_columns
        )
        sql = f"""
            SELECT
                {selected},
                ST_AsGeoJSON(
                    ST_Transform(t.{quote_identifier(collection.geometry_column)}, 4326),
                    6
                )::jsonb AS geometry
            FROM {collection.qualified_table} AS t
            WHERE t.{quote_identifier(collection.id_column)} = $1
        """.strip()
        return PreparedQuery(sql=sql, parameters=(feature_id,))

    @staticmethod
    def nearest_query(collection: CollectionDefinition, request: NearestQuery) -> PreparedQuery:
        selected = ",\n                ".join(
            f"t.{quote_identifier(column)}" for column in collection.selectable_columns
        )
        geometry = f"t.{quote_identifier(collection.geometry_column)}"
        point_4326 = "ST_SetSRID(ST_MakePoint($1, $2), 4326)"
        point_source = f"ST_Transform({point_4326}, {collection.srid})"
        if collection.geography_column is not None:
            geography = f"t.{quote_identifier(collection.geography_column)}"
        elif collection.srid == 4326:
            geography = f"{geometry}::geography"
        else:
            geography = f"ST_Transform({geometry}, 4326)::geography"

        conditions = ["TRUE"]
        parameters: list[Any] = [request.longitude, request.latitude]

        if request.category is not None:
            if "category" not in collection.properties:
                raise ValueError("This collection does not expose a category property")
            parameters.append(request.category)
            conditions.append(f"t.{quote_identifier('category')} = ${len(parameters)}")

        if request.radius_meters is not None:
            parameters.append(request.radius_meters)
            conditions.append(
                f"ST_DWithin({geography}, {point_4326}::geography, ${len(parameters)})"
            )

        parameters.append(min(request.limit, 100))
        sql = f"""
            SELECT
                {selected},
                ST_AsGeoJSON(ST_Transform({geometry}, 4326), 6)::jsonb AS geometry,
                ST_Distance({geography}, {point_4326}::geography) AS distance_meters
            FROM {collection.qualified_table} AS t
            WHERE {" AND ".join(conditions)}
            ORDER BY {geometry} <-> {point_source}, distance_meters
            LIMIT ${len(parameters)}
        """.strip()
        return PreparedQuery(sql=sql, parameters=tuple(parameters))

    @staticmethod
    def tile_query(collection: CollectionDefinition, z: int, x: int, y: int) -> PreparedQuery:
        properties = ", ".join(
            f"t.{quote_identifier(column)}" for column in collection.selectable_columns
        )
        geometry_column = f"t.{quote_identifier(collection.geometry_column)}"
        sql = f"""
            WITH bounds AS (
                SELECT
                    ST_TileEnvelope($1, $2, $3) AS web_mercator,
                    ST_Transform(ST_TileEnvelope($1, $2, $3), {collection.srid}) AS source
            ), tile_data AS (
                SELECT
                    {properties},
                    ST_AsMVTGeom(
                        ST_Transform({geometry_column}, 3857),
                        bounds.web_mercator,
                        4096,
                        64,
                        TRUE
                    ) AS geom
                FROM {collection.qualified_table} AS t
                CROSS JOIN bounds
                WHERE {geometry_column} && bounds.source
                  AND ST_Intersects({geometry_column}, bounds.source)
                LIMIT 10000
            )
            SELECT ST_AsMVT(tile_data, $4, 4096, 'geom') FROM tile_data
        """.strip()
        return PreparedQuery(sql=sql, parameters=(z, x, y, collection.id))

    @staticmethod
    def spatial_join(
        left: CollectionDefinition, right: CollectionDefinition, query: JoinQuery, maximum: int
    ) -> PreparedQuery:
        a = f"a.{quote_identifier(left.geometry_column)}"
        b = f"b.{quote_identifier(right.geometry_column)}"
        params: list[Any] = []
        if isinstance(query, DistanceJoinQuery):

            def geography(alias: str, c: CollectionDefinition, geom: str) -> str:
                if c.geography_column:
                    return f"{alias}.{quote_identifier(c.geography_column)}"
                return f"ST_Transform({geom},4326)::geography"

            a = geography("a", left, a)
            b = geography("b", right, b)
            condition = f"ST_DWithin({a}, {b}, $1)"
            params.append(query.distance_meters)
        else:
            if right.srid != left.srid:
                a = f"ST_Transform({a},{right.srid})"
            condition = f"ST_Intersects({a}, {b})"
        params.append(min(maximum, query.limit, left.max_limit, right.max_limit))
        sql = f"""
            SELECT a.{quote_identifier(left.id_column)} AS left_id,
                   b.{quote_identifier(right.id_column)} AS right_id
            FROM {left.qualified_table} AS a
            JOIN {right.qualified_table} AS b ON {condition}
            ORDER BY 1,2 LIMIT ${len(params)}
        """
        return PreparedQuery(sql, tuple(params))

    @staticmethod
    def aggregate(c: CollectionDefinition, query: AggregateQuery, maximum: int) -> PreparedQuery:
        def column(name: str) -> str:
            if name not in c.selectable_columns:
                raise ValueError("Aggregation property not allowed")
            return "t." + quote_identifier(name)

        if query.operation != "count" and query.field is None:
            raise ValueError("This operation requires a field")
        field = column(query.field) if query.field is not None else "*"
        grouping = ""
        key = ""
        if query.group_by is not None:
            key = f"{column(query.group_by)} AS group_key, "
            grouping = "GROUP BY 1 ORDER BY 1"
        params: list[Any] = []
        where = "TRUE"
        if query.filter is not None:
            where = predicate(c, query.filter, query.filter_lang, params)
        params.append(min(maximum, query.limit, c.max_limit))
        sql = f"""SELECT {key}{query.operation}({field}) AS value
              FROM {c.qualified_table} AS t WHERE {where}
              {grouping} LIMIT ${len(params)}"""
        return PreparedQuery(sql, tuple(params))

    @staticmethod
    def snapshot(c: CollectionDefinition, feature_id: int, fields: list[str]) -> PreparedQuery:
        if not fields or not set(fields) <= set(c.writable_properties):
            raise ValueError("Property is not writable")
        columns = ", ".join(quote_identifier(name) for name in sorted(fields))
        return PreparedQuery(
            f"SELECT xmin::text AS row_version_, {columns} FROM {c.qualified_table} "
            f"WHERE {quote_identifier(c.id_column)}=$1",
            (feature_id,),
        )

    @staticmethod
    def update(
        c: CollectionDefinition, feature_id: int, version: str, changes: dict[str, Any]
    ) -> PreparedQuery:
        if not changes or not set(changes) <= set(c.writable_properties):
            raise ValueError("Property is not writable")
        fields = sorted(changes)
        assignments = ", ".join(f"{quote_identifier(k)}=${i}" for i, k in enumerate(fields, 3))
        return PreparedQuery(
            f"UPDATE {c.qualified_table} SET {assignments} "
            f"WHERE {quote_identifier(c.id_column)}=$1 AND xmin::text=$2 "
            f"RETURNING {', '.join(quote_identifier(k) for k in fields)}",
            (feature_id, version, *(changes[k] for k in fields)),
        )
