"""Projects API endpoints."""

import hashlib
import os
import uuid
from pathlib import Path
from typing import List

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile, status

from ghsci.api.exceptions import NotFoundError
from ghsci.api.models import FilesystemProject, ProjectCreateRequest, SimpleResponse
from ghsci.settings.example_defaults import (
    EXAMPLE_PROJECT_NAME,
    ensure_example_data,
    is_example_project,
)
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
    import duckdb

    from ghsci.settings.core_config import CoreConfig

    root = get_projects_root()
    items = []
    try:
        if not root.exists():
            raise HTTPException(
                status_code=500, detail=f"Projects root not found: {root}"
            )

        # Get project IDs from database using direct connection
        from ghsci.settings import get_settings

        settings = get_settings()
        db_path = str(settings.core.db_url)
        conn = duckdb.connect(db_path)
        projects_db = conn.execute("SELECT id, name FROM projects").fetchall()
        conn.close()

        project_map = {}
        for row in projects_db:
            project_map[row[1]] = str(row[0])  # Map name to ID

        for child in sorted(root.iterdir()):
            if child.is_dir():
                cfg = child / "config.yaml"
                if cfg.exists():
                    project_id = project_map.get(child.name, "unknown")
                    items.append(
                        {"id": project_id, "name": child.name, "configPath": str(cfg)}
                    )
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
        # Check for duplicate name in database first
        from ghsci.api.services.projects_service import ProjectsService

        async with ProjectsService() as svc:
            if await svc.name_exists(request.name):
                raise HTTPException(
                    status_code=400,
                    detail=f"Project '{request.name}' already exists. Please choose a different name.",
                )
            # Create the project (this handles both DB and filesystem)
            created_project = await svc.create_project(request)

        return {"name": request.name, "path": str(get_projects_root() / request.name)}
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
    from ghsci.settings.loader import get_active_project_name

    name = get_active_project_name()  # Return name for frontend compatibility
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

    # Safety check: don't delete if it's the active project
    from ghsci.settings.loader import get_active_project_name

    active_name = get_active_project_name()
    if active_name == project_name:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot delete the active project '{project_name}'. Please switch to another project first or clear the active project.",
        )

    # Safety check: don't delete the example project
    if is_example_project(project_name):
        raise HTTPException(
            status_code=403,
            detail="Cannot delete the example project. This is a system project required for demonstration purposes.",
        )

    # Delete from database first
    try:
        from ghsci.api.services.projects_service import ProjectsService

        async with ProjectsService() as svc:
            # Check if project exists in database
            if not await svc.name_exists(project_name):
                raise HTTPException(
                    status_code=404,
                    detail=f"Project '{project_name}' not found in database",
                )
            await svc.delete_project(project_name)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to delete project from database: {str(e)}",
        )

    # Delete the project directory if it exists
    if project_dir.exists() and project_dir.is_dir():
        try:
            shutil.rmtree(project_dir)
        except PermissionError as e:
            raise HTTPException(
                status_code=403,
                detail=f"Permission denied: Cannot delete project directory '{project_name}'. {str(e)}",
            )
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to delete project directory: {str(e)}",
            )

    return SimpleResponse(message=f"Project '{project_name}' deleted successfully")


@router.post(
    "/projects/{project_name}/duplicate",
    status_code=status.HTTP_201_CREATED,
    summary="Duplicate a project",
    description="Creates a new project by deep-copying an existing one (use case: duplicate example)",
)
async def duplicate_project(project_name: str, new_name: str = Form(...)):
    import shutil

    from ghsci.utils.paths import sanitize_directory_name

    src_root = get_projects_root()
    src_dir = src_root / project_name
    if not src_dir.exists() or not src_dir.is_dir():
        raise HTTPException(
            status_code=404, detail=f"Project not found: {project_name}"
        )

    # Enforce immutability for example (only allow duplicate but not modify/delete)
    if not is_example_project(project_name):
        # We allow duplication for any project, but the main target is example
        pass

    safe_name = sanitize_directory_name(new_name)
    if not safe_name:
        raise HTTPException(status_code=400, detail="Invalid new_name")

    dst_dir = src_root / safe_name
    if dst_dir.exists():
        raise HTTPException(
            status_code=409, detail=f"Project '{safe_name}' already exists"
        )

    try:
        shutil.copytree(src_dir, dst_dir)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to duplicate project: {e}")

    # Create DB row for new project if missing
    try:
        from ghsci.api.models import ProjectRegion
        from ghsci.api.services.projects_service import ProjectsService

        async with ProjectsService() as svc:
            if await svc.name_exists(safe_name):
                # Already exists in DB; nothing to do
                pass
            else:
                req = ProjectCreateRequest(
                    name=safe_name,
                    description=f"Duplicated from '{project_name}'",
                    region=ProjectRegion(
                        name=safe_name, bounds=[0, 0, 1, 1], crs="EPSG:4326"
                    ),
                    indicators=[],
                    createDirectories=False,
                    writeConfigTemplate=False,
                )
                await svc.create_project(req)
    except Exception as e:
        # Cleanup filesystem on DB failure
        try:
            shutil.rmtree(dst_dir)
        except Exception:
            pass
        raise HTTPException(
            status_code=500, detail=f"Failed to register duplicated project: {e}"
        )

    return {"name": safe_name, "path": str(dst_dir)}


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

    # Look up project UUID from name
    from ghsci.settings.loader import get_project_id_by_name

    project_id = get_project_id_by_name(project_name)
    if not project_id:
        # If project exists on filesystem but not in DB, create a minimal entry
        from ghsci.api.models import ProjectRegion
        from ghsci.api.services.projects_service import ProjectsService

        async with ProjectsService() as svc:
            # Create a minimal ProjectCreateRequest for DB insertion
            minimal_request = ProjectCreateRequest(
                name=project_name,
                description=f"Auto-created entry for existing filesystem project '{project_name}'",
                region=ProjectRegion(
                    name=project_name, bounds=[0.0, 0.0, 1.0, 1.0], crs="EPSG:4326"
                ),  # Placeholder
                indicators=[],
                createDirectories=False,
                writeConfigTemplate=False,
            )
            created_project = await svc.create_project(minimal_request)
            project_id = created_project.id  # Use the newly generated ID

    # If selecting the built-in example project, ensure its data files exist (idempotent)
    if is_example_project(project_name):
        try:
            ensure_example_data(project_dir)
        except Exception as e:
            # Surface a clear error; better to fail selection than proceed with broken data
            raise HTTPException(
                status_code=500,
                detail=f"Failed to ensure example project data: {e}",
            )

    # Persist UUID to .meta.json
    set_active_project(project_id)
    from ghsci.settings import reload_settings

    # Clear all caches and reload settings to ensure fresh config path
    reload_settings()

    # Verify the new config path after reload
    from ghsci.settings.loader import get_config_path

    new_config_path = get_config_path()

    # Debug logging
    print(f"🔄 PROJECT SWITCHED: '{project_name}' (ID: {project_id})")
    print(f"📁 Project directory: {project_dir}")
    print(f"📄 Old config path: {config_path}")
    print(f"📄 New config path: {new_config_path}")
    print(f"✅ Config path updated: {config_path != new_config_path}")

    return SimpleResponse(
        message=f"Active project set to '{project_name}' (ID: {project_id})"
    )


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
