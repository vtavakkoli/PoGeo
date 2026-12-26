"""Bounded CQL2 property predicates. Both encodings share one SQL compiler."""

from __future__ import annotations

import json
import math
from typing import Any

from lark import Lark, Transformer_NonRecursive, UnexpectedInput
from lark.exceptions import VisitError

from pogeo.catalog import CollectionDefinition, quote_identifier

_TEXT = Lark(
    r"""
?start: disjunction
?disjunction: conjunction ("OR"i conjunction)+ -> or_expr
            | conjunction
?conjunction: term ("AND"i term)+ -> and_expr
            | term
?term: "NOT"i term -> negate
     | "(" disjunction ")"
     | "S_INTERSECTS"i "(" prop "," geometry ")" -> s_intersects
     | prop CMP scalar -> compare
     | prop "IS"i "NULL"i -> is_null
     | prop "IS"i "NOT"i "NULL"i -> not_null
     | prop "LIKE"i string -> like
     | prop "NOT"i "LIKE"i string -> not_like
     | prop "BETWEEN"i scalar "AND"i scalar -> between
     | prop "NOT"i "BETWEEN"i scalar "AND"i scalar -> not_between
     | prop "IN"i values -> in_list
     | prop "NOT"i "IN"i values -> not_in
?geometry: "POINT"i "(" number number ")" -> point
         | "BBOX"i "(" number "," number "," number "," number ")" -> bbox
values: "(" scalar ("," scalar)* ")"
prop: /[a-zA-Z_][a-zA-Z_0-9]*/ | /"[a-zA-Z_][a-zA-Z_0-9]*"/
CMP: "<>" | "<=" | ">=" | "=" | "<" | ">"
number: SIGNED_NUMBER
?scalar: string | number
       | "TRUE"i -> yes
       | "FALSE"i -> no
string: /'([^']|'')*'/
%import common.SIGNED_NUMBER
%import common.WS
%ignore WS
""",
    parser="lalr",
)


class _ToJSON(Transformer_NonRecursive):  # type: ignore[type-arg]  # not generic at runtime
    def __default__(self, data: str, children: list[Any], meta: Any) -> Any:
        match data:
            case "prop":
                return {"property": children[0].strip('"')}
            case "string":
                return children[0][1:-1].replace("''", "'")
            case "number":
                value = children[0]
                return float(value) if any(c in value for c in ".eE") else int(value)
            case "yes" | "no":
                return data == "yes"
            case "point":
                return {"type": "Point", "coordinates": children}
            case "bbox":
                return {"bbox": children}
            case "values":
                return children
            case "compare":
                return {"op": str(children[1]), "args": [children[0], children[2]]}
        op = str(data).removeprefix("not_")
        op = {
            "or_expr": "or",
            "and_expr": "and",
            "negate": "not",
            "is_null": "isNull",
            "null": "isNull",
            "in_list": "in",
        }.get(op, op)
        expr = {"op": op, "args": children}
        return {"op": "not", "args": [expr]} if data.startswith("not_") else expr


def predicate(
    collection: CollectionDefinition,
    expression: str | dict[str, Any],
    language: str,
    parameters: list[Any],
) -> str:
    try:
        if isinstance(expression, str):
            if len(expression) > 8192:
                raise ValueError
            tree = (
                json.loads(expression)
                if language == "cql2-json"
                else _ToJSON().transform(_TEXT.parse(expression))
            )
        else:
            if language != "cql2-json" or len(json.dumps(expression)) > 8192:
                raise ValueError
            tree = expression
    except (ValueError, RecursionError, VisitError, UnexpectedInput) as exc:
        raise ValueError("Invalid or oversized CQL2 filter") from exc

    def bind(value: Any) -> str:
        if (
            not isinstance(value, (str, bool, int, float))
            or (isinstance(value, float) and not math.isfinite(value))
            or (type(value) is int and not -(2**63) <= value < 2**63)
        ):
            raise ValueError("Expected finite CQL2 scalar")
        parameters.append(value)
        suffix = "::double precision" if type(value) is float else ""
        return f"${len(parameters)}{suffix}"

    def compile_node(node: Any, depth: int = 0) -> str:
        if depth > 16 or not isinstance(node, dict) or set(node) != {"op", "args"}:
            raise ValueError("Invalid or deeply nested CQL2 predicate")
        op, args = node["op"], node["args"]
        if not isinstance(op, str) or not isinstance(args, list) or not args:
            raise ValueError("Invalid CQL2 operator or arguments")
        op = op.lower()
        if op in ("and", "or") and len(args) >= 2:
            parts = [compile_node(arg, depth + 1) for arg in args]
            return "(" + f" {op.upper()} ".join(parts) + ")"
        if op == "not" and len(args) == 1:
            return f"(NOT {compile_node(args[0], depth + 1)})"
        prop = args[0]
        if (
            op == "s_intersects"
            and len(args) == 2
            and prop == {"property": collection.geometry_column}
        ):
            literal = args[1]
            match literal:
                case {"bbox": [x, y, east, north]} if len(literal) == 1:
                    coords = [x, y, east, north]
                case {"type": "Point", "coordinates": [x, y]} if len(literal) == 2:
                    coords = [x, y]
                case _:
                    raise ValueError("Expected a CQL2 point or bounding box")
            if not all(
                type(v) in (float, int) and abs(v) <= bound
                for v, bound in zip(coords, [180, 90, 180, 90], strict=False)
            ):
                raise ValueError("Invalid CRS84 coordinates")
            values = ", ".join(bind(float(v)) for v in coords)
            if len(coords) == 4:
                if x >= east or y >= north:
                    raise ValueError("Invalid CRS84 bounds")
                geom = f"ST_MakeEnvelope({values},4326)"
            else:
                geom = f"ST_SetSRID(ST_Point({values}),4326)"
            column = quote_identifier(collection.geometry_column)
            return f"ST_Intersects(t.{column},ST_Transform({geom},{collection.srid}))"
        if (
            not isinstance(prop, dict)
            or set(prop) != {"property"}
            or prop["property"] not in collection.selectable_columns
        ):
            raise ValueError("CQL2 property not allowed")
        column = "t." + quote_identifier(prop["property"])
        if op == "isnull" and len(args) == 1:
            return f"({column} IS NULL)"
        if op == "between" and len(args) == 3:
            return f"({column} BETWEEN {bind(args[1])} AND {bind(args[2])})"
        if len(args) == 2:
            value = args[1]
            if op in ("=", "<>", ">", "<", ">=", "<="):
                return f"({column} {op} {bind(value)})"
            if op == "like" and isinstance(value, str):
                return f"({column} LIKE {bind(value)})"
            if op == "in" and isinstance(value, list) and value:
                items = ", ".join(bind(v) for v in value)
                return f"({column} IN ({items}))"
        raise ValueError("Unsupported CQL2 operator or arity")

    return compile_node(tree)
