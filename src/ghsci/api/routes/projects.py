"""Projects API endpoints."""

import hashlib
import os
import uuid
from pathlib import Path
from typing import List

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile, status

from ghsci.api.exceptions import NotFoundError
from ghsci.api.models import FilesystemProject, ProjectCreateRequest, SimpleResponse
from ghsci.settings.loader import (
    get_active_project,
    get_projects_root,
    set_active_project,
)

router = APIRouter()


@router.get(
    "/projects",
    response_model=List[FilesystemProject],
    summary="List filesystem projects",
    description="Lists projects found under projects_root that contain a config.yaml.",
)
async def list_projects() -> List[FilesystemProject]:
    root = get_projects_root()
    items = []
    try:
        if not root.exists():
            raise HTTPException(
                status_code=500, detail=f"Projects root not found: {root}"
            )
        for child in sorted(root.iterdir()):
            if child.is_dir():
                cfg = child / "config.yaml"
                if cfg.exists():
                    items.append({"name": child.name, "configPath": str(cfg)})
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to list filesystem projects: {e}"
        )
    return [FilesystemProject(**item) for item in items]


@router.post(
    "/projects",
    status_code=status.HTTP_201_CREATED,
    summary="Create a new filesystem project",
    description="Creates a new project directory and optionally a config.yaml template.",
)
async def create_project(request: ProjectCreateRequest):
    try:
        root = get_projects_root()
        project_dir = root / request.name
        if project_dir.exists():
            raise HTTPException(
                status_code=400,
                detail=f"Project '{request.name}' already exists at {project_dir}",
            )

        if request.createDirectories:
            data_dir = project_dir / "data"
            (data_dir / "osm").mkdir(parents=True, exist_ok=True)
            (data_dir / "population").mkdir(parents=True, exist_ok=True)
            (project_dir / "output").mkdir(parents=True, exist_ok=True)
        else:
            project_dir.mkdir(parents=True, exist_ok=True)

        if request.initialSettings is not None or request.writeConfigTemplate:
            cfg_path = project_dir / "config.yaml"
            if not cfg_path.exists():
                if request.initialSettings is not None:
                    template = request.initialSettings
                else:
                    template = {
                        "region": request.region.model_dump(),
                        "network": {},
                        "raster": {},
                        "population": {
                            "type": "ghspop",
                            "year": 2025,
                            "resolution": "3ss",
                        },
                        "osm": {"type": "file", "file": "extract.pbf"},
                        "pois": {"type": "file", "file": "osm_pois_definition.csv"},
                    }
                import yaml

                cfg_path.write_text(
                    yaml.safe_dump(template, sort_keys=False, allow_unicode=True)
                )

        return {"name": request.name, "path": str(project_dir)}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to create project: {e}")


## Specific routes MUST come before generic routes with path parameters
## Order matters in FastAPI! /projects/active must be before /projects/{project_name}


@router.get(
    "/projects/active",
    response_model=SimpleResponse,
    summary="Get active project",
    description="Returns the currently active project name, if set.",
)
async def get_active_project_endpoint() -> SimpleResponse:
    name = get_active_project()
    return SimpleResponse(message=name or "")


@router.delete(
    "/projects/active",
    response_model=SimpleResponse,
    summary="Clear active project",
    description="Clears the active project and redirects to project selector.",
)
async def clear_active_project() -> SimpleResponse:
    """Clear the active project and reload settings."""
    from ghsci.settings import reload_settings

    # Clear active project
    set_active_project(None)
    reload_settings()

    return SimpleResponse(message="Active project cleared")


## Generic routes with path parameters come AFTER specific routes


@router.get(
    "/projects/{project_name}",
    summary="Get filesystem project by name",
    description="Returns basic info for a single filesystem project.",
)
async def get_filesystem_project(project_name: str):
    root = get_projects_root()
    project_dir = root / project_name
    cfg = project_dir / "config.yaml"
    exists = project_dir.exists() and project_dir.is_dir() and cfg.exists()
    return {"name": project_name, "configPath": str(cfg), "exists": exists}


@router.delete(
    "/projects/{project_name}",
    response_model=SimpleResponse,
    summary="Delete a project",
    description="Deletes a project directory and all its contents. Cannot delete the active project.",
)
async def delete_project(project_name: str) -> SimpleResponse:
    """Delete a project directory and all its contents."""
    import shutil

    root = get_projects_root()
    project_dir = root / project_name

    # Check if project exists
    if not project_dir.exists() or not project_dir.is_dir():
        raise HTTPException(
            status_code=404, detail=f"Project '{project_name}' not found"
        )

    # Safety check: don't delete if it's the active project
    active = get_active_project()
    if active == project_name:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot delete the active project '{project_name}'. Please switch to another project first or clear the active project.",
        )

    # Delete the project directory
    try:
        shutil.rmtree(project_dir)
        return SimpleResponse(message=f"Project '{project_name}' deleted successfully")
    except PermissionError as e:
        raise HTTPException(
            status_code=403,
            detail=f"Permission denied: Cannot delete project '{project_name}'. {str(e)}",
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to delete project '{project_name}': {str(e)}",
        )


@router.post(
    "/projects/{project_name}/select",
    response_model=SimpleResponse,
    summary="Select active project",
    description="Sets the active project and persists it to metadata.",
)
async def select_active_project(project_name: str) -> SimpleResponse:
    # Validate existence of project directory and config.yaml
    projects_root = get_projects_root()
    project_dir = projects_root / project_name
    config_path = project_dir / "config.yaml"

    if not project_dir.exists() or not project_dir.is_dir():
        raise HTTPException(
            status_code=400, detail=f"Project directory does not exist: {project_dir}"
        )
    if not config_path.exists():
        raise HTTPException(
            status_code=400,
            detail=f"Missing config.yaml for project '{project_name}': {config_path}",
        )

    # Persist to .meta.json; rely on loader precedence (ENV overrides still win)
    set_active_project(project_name)
    from ghsci.settings import reload_settings

    reload_settings()
    return SimpleResponse(message=f"Active project set to '{project_name}'")


@router.get(
    "/projects/fs",
    summary="List filesystem projects",
    description="Lists projects found under projects_root that contain a config.yaml.",
)
async def list_filesystem_projects():
    root = get_projects_root()
    items = []
    try:
        if not root.exists():
            raise HTTPException(
                status_code=500, detail=f"Projects root not found: {root}"
            )
        for child in sorted(root.iterdir()):
            if child.is_dir():
                cfg = child / "config.yaml"
                if cfg.exists():
                    items.append({"name": child.name, "configPath": str(cfg)})
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to list filesystem projects: {e}"
        )
    return items


@router.get(
    "/projects/{project_name}/files",
    summary="List project files (scoped and filtered)",
    description=(
        "Lists project-relative files for UI selection. Supports kind=region to filter vector files. "
        "Returns project-relative paths only."
    ),
)
async def list_project_files(
    project_name: str,
    kind: str = Query("region", description="Logical kind of files to list"),
    max_results: int = Query(
        200, ge=1, le=2000, description="Maximum number of files to return"
    ),
):
    root = get_projects_root()
    project_dir = root / project_name
    if not project_dir.exists() or not project_dir.is_dir():
        raise HTTPException(
            status_code=404, detail=f"Project not found: {project_name}"
        )

    # Define allowed roots relative to project
    candidate_dirs = [project_dir, project_dir / "data"]
    # Define allowed extensions
    if kind == "region":
        allowed_ext = {".geojson", ".gpkg", ".parquet", ".json"}
    else:
        allowed_ext = set()

    results: list[dict] = []

    def is_safe_path(base: Path, target: Path) -> bool:
        try:
            return target.resolve().is_relative_to(base.resolve())
        except Exception:
            return False

    def scan_dir(base: Path) -> None:
        # Shallow scan up to depth 4
        stack: list[tuple[Path, int]] = [(base, 0)]
        while stack and len(results) < max_results:
            current, depth = stack.pop()
            if depth > 4:
                continue
            try:
                for entry in sorted(current.iterdir()):
                    # Skip hidden files/dirs
                    if entry.name.startswith("."):
                        continue
                    # Ensure safe
                    if not is_safe_path(base, entry):
                        continue
                    if entry.is_dir():
                        stack.append((entry, depth + 1))
                        continue
                    if allowed_ext and entry.suffix.lower() not in allowed_ext:
                        continue
                    rel = entry.relative_to(project_dir)
                    results.append({"path": str(rel)})
                    if len(results) >= max_results:
                        break
            except Exception:
                # Ignore unreadable directories
                continue

    for d in candidate_dirs:
        if d.exists() and d.is_dir():
            scan_dir(d)

    return {"files": results}


@router.post(
    "/projects/{project_name}/files/upload",
    summary="Upload file to project",
    description="Upload a file to the specified project's data directory based on kind.",
)
async def upload_project_file(
    project_name: str,
    kind: str = Form(..., description="File kind: region, osm, pois, population"),
    file: UploadFile = File(..., description="File to upload"),
    filename: str = Form(None, description="Optional filename override"),
):
    """Upload a file to the project's data directory based on kind."""
    root = get_projects_root()
    project_dir = root / project_name

    # Validate project exists
    if not project_dir.exists() or not project_dir.is_dir():
        raise HTTPException(
            status_code=404, detail=f"Project not found: {project_name}"
        )

    # Define allowed extensions and target directories by kind
    kind_config = {
        "region": {
            "extensions": {".geojson", ".gpkg", ".parquet", ".json"},
            "target_dir": "data/regions",
            "max_size": 100 * 1024 * 1024,  # 100MB
        },
        "osm": {
            "extensions": {".pbf", ".osm.pbf"},
            "target_dir": "data/osm",
            "max_size": 500 * 1024 * 1024,  # 500MB
        },
        "pois": {
            "extensions": {".csv"},
            "target_dir": "data/pois",
            "max_size": 10 * 1024 * 1024,  # 10MB
        },
        "population": {
            "extensions": {".tif", ".tiff"},
            "target_dir": "data/population",
            "max_size": 500 * 1024 * 1024,  # 500MB
        },
    }

    if kind not in kind_config:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid kind '{kind}'. Must be one of: {list(kind_config.keys())}",
        )

    config = kind_config[kind]

    # Validate file extension
    file_ext = Path(file.filename or "").suffix.lower()
    if file_ext not in config["extensions"]:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid file extension '{file_ext}'. Allowed: {config['extensions']}",
        )

    # Determine target directory and filename
    target_dir = project_dir / config["target_dir"]
    target_dir.mkdir(parents=True, exist_ok=True)

    # Use provided filename or generate from original
    if filename:
        # Sanitize filename
        safe_filename = "".join(c for c in filename if c.isalnum() or c in "._-")
        if not safe_filename:
            safe_filename = f"upload_{uuid.uuid4().hex[:8]}{file_ext}"
    else:
        # Use original filename or generate one
        original_name = file.filename or f"upload_{uuid.uuid4().hex[:8]}"
        safe_filename = "".join(c for c in original_name if c.isalnum() or c in "._-")
        if not safe_filename:
            safe_filename = f"upload_{uuid.uuid4().hex[:8]}{file_ext}"

    # Ensure unique filename
    target_path = target_dir / safe_filename
    counter = 1
    while target_path.exists():
        name_parts = safe_filename.rsplit(".", 1)
        if len(name_parts) == 2:
            safe_filename = f"{name_parts[0]}_{counter}.{name_parts[1]}"
        else:
            safe_filename = f"{safe_filename}_{counter}"
        target_path = target_dir / safe_filename
        counter += 1

    # Read and validate file size
    content = await file.read()
    if len(content) > config["max_size"]:
        raise HTTPException(
            status_code=413,
            detail=f"File too large. Maximum size for {kind} files: {config['max_size']} bytes",
        )

    # Write file
    try:
        target_path.write_bytes(content)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save file: {str(e)}")

    # Return project-relative path
    relative_path = target_path.relative_to(project_dir)
    return {"path": str(relative_path), "size": len(content), "filename": safe_filename}
