import pytest


@pytest.mark.integration
def test_get_settings_no_active_project(client, clear_active_project):
    resp = client.get("/api/v1/settings")
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("config") == {}


@pytest.mark.integration
def test_put_settings_requires_active_project(client, clear_active_project):
    resp = client.put("/api/v1/settings", json={"region": {"type": "bounds"}})
    assert resp.status_code == 400


@pytest.mark.integration
def test_settings_reload_with_active_project(client, select_project):
    resp = client.post("/api/v1/settings/reload")
    assert resp.status_code == 200
    data = resp.json()
    assert "config" in data
    assert isinstance(data["config"], dict)
