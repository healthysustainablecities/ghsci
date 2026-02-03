import pytest


@pytest.mark.integration
def test_status_ok(client):
    resp = client.get("/api/v1/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("status") == "ok"
