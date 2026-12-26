import httpx
import pytest
from pydantic import ValidationError

from pogeo.catalog import CollectionDefinition
from pogeo.models import FeatureQuery, NearestQuery
from pogeo.wfs import WFSClient, WFSUpstreamError


def collection(provider: str, url: str = "https://maps.example.org/items") -> CollectionDefinition:
    return CollectionDefinition.model_validate(
        dict(
            id="stations",
            title="Stations",
            provider=provider,
            items_url=url,
            id_column="FID",
            properties=["name"],
        )
    )


@pytest.mark.parametrize("provider", ["arcgis", "ogcapi"])
@pytest.mark.asyncio
async def test_remote(provider: str) -> None:
    def respond(req: httpx.Request) -> httpx.Response:
        params = req.url.params
        if provider == "arcgis":
            assert params["geometry"] == "1.0,2.0,3.0,4.0"
            assert params["where"] == "name='O''Neil'"
            assert params["resultRecordCount"] == "1"
            assert params["resultOffset"] == "4"
            assert params["outFields"] == "FID,name"
        else:
            assert params["bbox"] == "1.0,2.0,3.0,4.0"
            assert params["limit"] == "1"
        item = {
            "type": "Feature",
            "properties": {"name": "O'Neil", "internal": 42, "FID": 7},
            "geometry": {"type": "Point", "coordinates": [2, 3]},
        }
        return httpx.Response(200, json={"type": "FeatureCollection", "features": [item, item]})

    client = WFSClient(1, transport=httpx.MockTransport(respond))
    try:
        payload = await client.query_features(
            collection(provider),
            FeatureQuery(
                collection_id="stations",
                bbox=[1, 2, 3, 4],
                offset=4 if provider == "arcgis" else 0,
                filters={"name": "O'Neil"} if provider == "arcgis" else {},
            ),
        )
        assert payload["numberReturned"] == 1
        assert payload["features"][0]["id"] == 7
        assert payload["features"][0]["properties"] == {"name": "O'Neil"}
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_bad_requests_and_upstream_errors() -> None:
    def respond(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": {"code": 400}})

    client = WFSClient(20, transport=httpx.MockTransport(respond))
    try:
        for provider in ("arcgis", "ogcapi"):
            with pytest.raises(ValidationError):
                collection(provider, "file:///tmp/x")
            with pytest.raises(ValueError, match="allowlisted"):
                await client.query_features(
                    collection(provider),
                    FeatureQuery(collection_id="stations", filters={"secret": "x"}),
                )
            with pytest.raises(WFSUpstreamError):
                await client.find_nearest(
                    collection(provider),
                    NearestQuery(collection_id="stations", longitude=2, latitude=3),
                )
        with pytest.raises(ValueError, match="Core"):
            await client.query_features(
                collection("ogcapi"), FeatureQuery(collection_id="stations", offset=1)
            )
    finally:
        await client.close()
