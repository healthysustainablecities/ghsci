"""Projects API endpoints."""

from fastapi import APIRouter, HTTPException
from typing import List
from ghsci.api.models import ProjectResponse, ProjectCreateRequest, ProjectUpdateRequest

router = APIRouter()


@router.get("/projects", response_model=List[ProjectResponse])
async def list_projects() -> List[ProjectResponse]:
    """List all projects."""
    # TODO: Implement actual project listing
    return []


@router.get("/projects/{project_name}", response_model=ProjectResponse)
async def get_project(project_name: str) -> ProjectResponse:
    """Get project by name."""
    # TODO: Implement actual project retrieval
    raise HTTPException(status_code=404, detail="Project not found")


@router.post("/projects", response_model=ProjectResponse)
async def create_project(request: ProjectCreateRequest) -> ProjectResponse:
    """Create a new project."""
    # TODO: Implement actual project creation
    raise HTTPException(status_code=501, detail="Project creation not implemented")


@router.put("/projects/{project_name}", response_model=ProjectResponse)
async def update_project(project_name: str, request: ProjectUpdateRequest) -> ProjectResponse:
    """Update an existing project."""
    # TODO: Implement actual project update
    raise HTTPException(status_code=501, detail="Project update not implemented")


@router.delete("/projects/{project_name}")
async def delete_project(project_name: str) -> dict:
    """Delete a project."""
    # TODO: Implement actual project deletion
    raise HTTPException(status_code=501, detail="Project deletion not implemented")
