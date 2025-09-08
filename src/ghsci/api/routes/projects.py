"""Projects API endpoints."""

from typing import List

from fastapi import APIRouter, HTTPException, status

from ghsci.api.exceptions import NotFoundError
from ghsci.api.models import (
    ProjectCreateRequest,
    ProjectResponse,
    ProjectUpdateRequest,
    SimpleResponse,
)
from ghsci.api.services.projects_service import ProjectsService

router = APIRouter()


@router.get(
    "/projects",
    response_model=List[ProjectResponse],
    summary="List all projects",
    description="Returns a list of all projects in the system.",
)
async def list_projects() -> List[ProjectResponse]:
    """List all projects."""
    async with ProjectsService() as service:
        return await service.list_projects()


@router.get(
    "/projects/{project_name}",
    response_model=ProjectResponse,
    summary="Get project by name",
    description="Retrieves a specific project by its name.",
)
async def get_project(project_name: str) -> ProjectResponse:
    """Get project by name."""
    async with ProjectsService() as service:
        project = await service.get_project(project_name)
        if not project:
            raise NotFoundError(f"Project '{project_name}' not found")
        return project


@router.post(
    "/projects",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new project",
    description="Creates a new project with the provided details.",
)
async def create_project(request: ProjectCreateRequest) -> ProjectResponse:
    """Create a new project."""
    async with ProjectsService() as service:
        try:
            return await service.create_project(request)
        except Exception as e:
            if "unique violation" in str(e).lower():
                raise HTTPException(
                    status_code=400,
                    detail=f"Project name '{request.name}' already exists",
                )
            raise HTTPException(
                status_code=500, detail=f"Failed to create project: {str(e)}"
            )


@router.put(
    "/projects/{project_name}",
    response_model=ProjectResponse,
    summary="Update project",
    description="Updates an existing project with the provided fields. Only provided fields are updated.",
)
async def update_project(
    project_name: str, update: ProjectUpdateRequest
) -> ProjectResponse:
    """Update an existing project."""
    async with ProjectsService() as service:
        updated = await service.update_project(project_name, update)
        if not updated:
            raise NotFoundError(f"Project '{project_name}' not found")
        return updated


@router.delete(
    "/projects/{project_name}",
    response_model=SimpleResponse,
    summary="Delete project",
    description="Deletes a project by name.",
)
async def delete_project(project_name: str) -> SimpleResponse:
    """Delete a project."""
    async with ProjectsService() as service:
        success = await service.delete_project(project_name)
        if not success:
            raise NotFoundError(f"Project '{project_name}' not found")
        return SimpleResponse(message=f"Project '{project_name}' deleted successfully")
