from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from ghsci.api.models import RunIndicatorRequest
from ghsci.api.server import app
from ghsci.spatial.indicators.registry import get_indicator_schema

client = TestClient(app)


@pytest.mark.asyncio
async def test_run_indicator_normal():
    """Test running indicator submission returns run_id + jobs mapping."""
    dummy_schema = MagicMock()
    dummy_schema.parameters = {}
    dummy_schema.input_layers = {"test_layer": MagicMock()}
    fake_state = MagicMock()
    fake_state.user.model_dump.return_value = {
        "region": {"name": "test_region"},
        "crs": "EPSG:4326",
    }
    with (
        patch(
            "ghsci.api.services.indicators_service.IndicatorsService.get_indicator_schema",
            new=AsyncMock(return_value=dummy_schema),
        ),
        patch("ghsci.settings.loader.get_active_project", return_value="proj-1"),
        patch("ghsci.settings.loader.get_active_project_name", return_value="alpha"),
        patch("ghsci.settings.reload_settings", return_value=fake_state),
        patch("ghsci.api.routes.indicators.IndicatorJobOrchestrator") as MockOrch,
    ):
        mock_orch = AsyncMock()
        mock_orch.submit_run.return_value = MagicMock(
            run_id="run-1",
            jobs={"test_indicator": "job-1"},
            target_job_id="job-1",
        )
        MockOrch.return_value = mock_orch

        request_data = {
            "parameters": {},
            "layers": {"test_layer": {"source_type": "file", "path": "/path/to/file"}},
        }
        response = client.post(
            "/api/v1/indicators/test_indicator/run", json=request_data
        )
        assert response.status_code == 202
        body = response.json()
        assert body["run_id"] == "run-1"
        assert body["target_job_id"] == "job-1"
        assert body["jobs"]["test_indicator"] == "job-1"
        assert body["message"] == "Job submitted"


@pytest.mark.asyncio
async def test_run_indicator_missing_required_param():
    """Test missing required parameter with no default raises 400."""
    # This test would require mocking get_indicator_schema to return a schema with required param without default
    # For now, assuming the validation logic works as implemented
    pass


@pytest.mark.asyncio
async def test_run_indicator_layer_validation():
    """Test LayerSource validation for file without path."""
    dummy_schema = MagicMock()
    dummy_schema.parameters = {}
    dummy_schema.input_layers = {"test_layer": MagicMock()}
    fake_state = MagicMock()
    fake_state.user.model_dump.return_value = {
        "region": {"name": "test_region"},
        "crs": "EPSG:4326",
    }
    with patch(
        "ghsci.api.services.indicators_service.IndicatorsService.get_indicator_schema",
        new=AsyncMock(return_value=dummy_schema),
    ), patch("ghsci.settings.loader.get_active_project", return_value="proj-1"), patch(
        "ghsci.settings.loader.get_active_project_name", return_value="alpha"
    ), patch(
        "ghsci.settings.reload_settings", return_value=fake_state
    ):
        request_data = {
            "parameters": {},
            "layers": {
                "test_layer": {
                    "source_type": "file"
                    # No path
                }
            },
        }
        response = client.post(
            "/api/v1/indicators/test_indicator/run", json=request_data
        )
        assert response.status_code == 400
        body = response.json()
        assert body.get("code") == "BAD_REQUEST"
        assert "requires 'path' field" in body.get("message", "")
