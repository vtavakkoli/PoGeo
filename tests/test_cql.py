import json
from pathlib import Path

import pytest

from pogeo.catalog import Catalog
from pogeo.models import AggregateQuery, FeatureQuery
from pogeo.sql import SQLBuilder

PLACES = Catalog.load(Path("config/collections.yaml")).get("places")


def test_equivalent_encodings_and_parameter_order():
    text = """district BETWEEN 1 AND 7 AND (category IN ('museum','park') OR NOT
          "name" LIKE 'Joe''s %') AND description IS NOT NULL"""
    doc = {
        "op": "and",
        "args": [
            {"op": "between", "args": [{"property": "district"}, 1, 7]},
            {
                "op": "or",
                "args": [
                    {"op": "in", "args": [{"property": "category"}, ["museum", "park"]]},
                    {
                        "op": "not",
                        "args": [{"op": "like", "args": [{"property": "name"}, "Joe's %"]}],
                    },
                ],
            },
            {"op": "not", "args": [{"op": "isNull", "args": [{"property": "description"}]}]},
        ],
    }

    def prepare(value, lang):
        return SQLBuilder.feature_query(
            PLACES,
            FeatureQuery(
                collection_id="places",
                filters={"district": 1},
                bbox=[0, 0, 20, 50],
                filter=value,
                filter_lang=lang,
            ),
        )

    a = prepare(text, "cql2-text")
    assert a == prepare(doc, "cql2-json") == prepare(json.dumps(doc), "cql2-json")
    assert a.parameters[4:] == (1, 1, 7, "museum", "park", "Joe's %", 100, 0)
    assert "Joe" not in a.sql and "BETWEEN $6 AND $7" in a.sql


@pytest.mark.parametrize(
    "bad",
    [
        "unlisted=4",
        "name = 'museum'; SELECT 1",
        "district=1 OR TRUE",
        "",
        "a" * 8193,
        "district = 1e500",
        "NOT " * 20 + "district=3",
        {"op": "=", "args": [{"property": "hidden"}, 1]},
        {"op": "=", "args": [{"property": "id"}, {}]},
        {"op": "in", "args": [{"property": "district"}, []]},
        {"op": "or", "args": []},
        {"op": "like", "args": [{"property": "name"}, 7]},
        {"op": "= ANY", "args": [{"property": "name"}, "x"]},
    ],
)
def test_bad_filters_fail_closed(bad):
    with pytest.raises(ValueError):
        SQLBuilder.feature_query(
            PLACES,
            FeatureQuery(
                collection_id="places",
                filter=bad,
                filter_lang="cql2-text" if isinstance(bad, str) else "cql2-json",
            ),
        )


def test_restricted_aggregation():
    with pytest.raises(ValueError, match="not allowed"):
        SQLBuilder.aggregate(PLACES, AggregateQuery(collection_id="places", group_by="geom"), 10)
    with pytest.raises(ValueError):
        AggregateQuery(collection_id="places", operation="now()")
