import pytest
from fastapi.testclient import TestClient


class _FakeGeocodingService:
    async def search(self, *, query, limit, countrycodes=None, accept_language=None):
        return {
            "places": [
                {
                    "id": "N123",
                    "display_name": f"{query} Result",
                }
            ]
        }

    async def details(self, *, prefixed_id, accept_language=None):
        return {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [0.0, 0.0]},
            "properties": {"id": prefixed_id},
        }


@pytest.mark.integration
def test_geocoding_search_and_details(app):
    original = getattr(app.state, "geocoding_service", None)
    try:
        with TestClient(app) as client:
            app.state.geocoding_service = _FakeGeocodingService()
            search_resp = client.get("/api/v1/geocoding/search", params={"q": "Paris"})
            assert search_resp.status_code == 200
            data = search_resp.json()
            assert data.get("total") == 1
            assert data.get("places")

            details_resp = client.get("/api/v1/geocoding/details/N123")
            assert details_resp.status_code == 200
            details = details_resp.json()
            assert details.get("properties", {}).get("id") == "N123"
    finally:
        if original is None:
            delattr(app.state, "geocoding_service")
        else:
            app.state.geocoding_service = original
