from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from ghsci.api.models import ProjectCreateRequest, ProjectRegion, ProjectUpdateRequest
from ghsci.api.routes.projects import router
from ghsci.api.server import app
from ghsci.api.services.projects_service import ProjectsService

client = TestClient(app)


@pytest.mark.asyncio
async def test_list_projects():
    """Test listing projects."""
    with patch("ghsci.api.routes.projects.ProjectsService") as MockService:
        mock_service = AsyncMock()
        mock_service.list_projects.return_value = []
        MockService.return_value.__aenter__.return_value = mock_service
        response = client.get("/api/v1/projects")
        assert response.status_code == 200
        assert response.json() == []


@pytest.mark.asyncio
async def test_create_project():
    """Test creating a project."""
    with patch("ghsci.api.routes.projects.ProjectsService") as MockService:
        mock_service = AsyncMock()
        mock_project = {
            "name": "test_project",
            "description": "Test description",
            "region": {
                "bounds": [1.0, 2.0, 3.0, 4.0],
                "crs": "EPSG:4326",
                "name": "test_region",
            },
            "indicators": ["indicator1"],
            "tags": ["test"],
            "metadata": {},
            "parameters": {},
            "createdAt": "2023-01-01T00:00:00Z",
        }
        mock_service.create_project.return_value = mock_project
        MockService.return_value.__aenter__.return_value = mock_service

        request_data = {
            "name": "test_project",
            "description": "Test description",
            "region": {
                "bounds": [1.0, 2.0, 3.0, 4.0],
                "crs": "EPSG:4326",
                "name": "test_region",
            },
            "indicators": ["indicator1"],
            "tags": ["test"],
            "metadata": {},
            "parameters": {},
        }
        response = client.post("/api/v1/projects", json=request_data)
        assert response.status_code == 201
        assert response.json()["name"] == "test_project"


@pytest.mark.asyncio
async def test_get_project():
    """Test getting a project."""
    with patch("ghsci.api.routes.projects.ProjectsService") as MockService:
        mock_service = AsyncMock()
        mock_project = {
            "name": "test_project",
            "description": "Test description",
            "region": {
                "bounds": [1.0, 2.0, 3.0, 4.0],
                "crs": "EPSG:4326",
                "name": "test_region",
            },
            "indicators": ["indicator1"],
            "tags": ["test"],
            "metadata": {},
            "parameters": {},
            "createdAt": "2023-01-01T00:00:00Z",
        }
        mock_service.get_project.return_value = mock_project
        MockService.return_value.__aenter__.return_value = mock_service

        response = client.get("/api/v1/projects/test_project")
        assert response.status_code == 200
        assert response.json()["name"] == "test_project"


@pytest.mark.asyncio
async def test_update_project():
    """Test updating a project."""
    with patch("ghsci.api.routes.projects.ProjectsService") as MockService:
        mock_service = AsyncMock()
        mock_project = {
            "name": "test_project",
            "description": "Updated description",
            "region": {
                "bounds": [1.0, 2.0, 3.0, 4.0],
                "crs": "EPSG:4326",
                "name": "test_region",
            },
            "indicators": ["indicator1", "indicator2"],
            "tags": ["test", "updated"],
            "metadata": {},
            "parameters": {},
            "createdAt": "2023-01-01T00:00:00Z",
        }
        mock_service.update_project.return_value = mock_project
        MockService.return_value.__aenter__.return_value = mock_service

        update_data = {
            "description": "Updated description",
            "indicators": ["indicator1", "indicator2"],
            "tags": ["test", "updated"],
        }
        response = client.put("/api/v1/projects/test_project", json=update_data)
        assert response.status_code == 200
        assert response.json()["description"] == "Updated description"


@pytest.mark.asyncio
async def test_delete_project():
    """Test deleting a project."""
    with patch("ghsci.api.routes.projects.ProjectsService") as MockService:
        mock_service = AsyncMock()
        mock_service.delete_project.return_value = True
        MockService.return_value.__aenter__.return_value = mock_service

        response = client.delete("/api/v1/projects/test_project")
        assert response.status_code == 200
        assert (
            response.json()["message"] == "Project 'test_project' deleted successfully"
        )


@pytest.mark.asyncio
async def test_get_project_not_found():
    """Test getting non-existent project."""
    with patch("ghsci.api.routes.projects.ProjectsService") as MockService:
        mock_service = AsyncMock()
        mock_service.get_project.return_value = None
        MockService.return_value.__aenter__.return_value = mock_service

        response = client.get("/api/v1/projects/nonexistent")
        assert response.status_code == 404


@pytest.mark.asyncio
async def test_create_project_duplicate_name():
    """Test creating project with duplicate name."""
    with patch("ghsci.api.routes.projects.ProjectsService") as MockService:
        mock_service = AsyncMock()
        mock_service.create_project.side_effect = Exception("unique violation")
        MockService.return_value.__aenter__.return_value = mock_service

        request_data = {
            "name": "duplicate_project",
            "description": "Test",
            "region": {
                "bounds": [1.0, 2.0, 3.0, 4.0],
                "crs": "EPSG:4326",
                "name": "test",
            },
            "indicators": [],
            "tags": [],
            "metadata": {},
            "parameters": {},
        }
        response = client.post("/api/v1/projects", json=request_data)
        assert response.status_code == 400
        assert "already exists" in response.json()["detail"]
