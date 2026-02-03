"""Projects API endpoints."""

import logging
import os
import shutil
import uuid
from pathlib import Path
from typing import List
from urllib.parse import quote

import yaml
from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import Response

from ghsci.api.models import (
    BoundsResponse,
    ProjectCreateInput,
    ProjectCreateRequest,
    ProjectResponse,
    ProjectSummary,
    SimpleResponse,
)
from ghsci.api.services.projects_service import ProjectsService
from ghsci.api.utils.names import is_safe_child, safe_path_component
from ghsci.settings.example_defaults import ensure_example_data, is_example_project
from ghsci.settings.loader import (
    get_active_project_name,
    get_projects_root,
    set_active_project,
)
from ghsci.utils.paths import project_relative

logger = logging.getLogger(__name__)
router = APIRouter()
admin = APIRouter(prefix="/admin", tags=["admin"])


@router.get(
    "/projects",
    response_model=List[ProjectSummary],
    summary="List projects (DB source of truth)",
    description="Lists projects from the database.",
)
async def list_projects() -> List[ProjectSummary]:
    try:
        async with ProjectsService() as svc:
            rows = await svc.list_projects_db()
            return [ProjectSummary(**row) for row in rows]
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to list projects: {e}")


@router.post(
    "/projects",
    status_code=status.HTTP_201_CREATED,
    response_model=ProjectResponse,
    summary="Create a new filesystem project",
    description="Creates a new project directory and optionally a config.yaml template.",
)
async def create_project(
    request: ProjectCreateInput, response: Response
) -> ProjectResponse:
    logger.info("Creating project '%s'", request.name)

    try:
        # Validate config and region
        if not request.config or "region" not in request.config:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Config must contain a region configuration",
            )

        # Build internal request model expected by service
        internal_req = ProjectCreateRequest(
            name=request.name,
            description=request.description,
            indicators=request.indicators,
            tags=request.tags,
            metadata=request.metadata,
            parameters=request.parameters,
            config=request.config,
        )

        async with ProjectsService() as svc:
            if await svc.name_exists(request.name):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Project '{request.name}' already exists.",
                )
            created_project = await svc.create_project(internal_req)
    except HTTPException:
        raise
    except PermissionError as exc:
        logger.error(
            "Permission error while creating project '%s': %s",
            request.name,
            exc,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission denied while creating project directory.",
        ) from exc
    except ValueError as exc:
        message = str(exc)
        status_code = (
            status.HTTP_409_CONFLICT
            if "already exists" in message.lower()
            else status.HTTP_400_BAD_REQUEST
        )
        logger.warning(
            "Project creation validation error for '%s': %s",
            request.name,
            message,
        )
        raise HTTPException(status_code=status_code, detail=message) from exc
    except RuntimeError as exc:
        logger.error(
            "Project initialization failed for '%s': %s",
            request.name,
            exc,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.exception("Unexpected error creating project '%s'", request.name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create project.",
        ) from exc

    safe_name = quote(created_project.name, safe="")
    response.headers["Location"] = f"/api/v1/projects/{safe_name}"
    logger.info(
        "Project '%s' created with id %s",
        created_project.name,
        created_project.id,
    )
    return created_project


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
    summary="Clear active project",
    description="Clears the active project and redirects to project selector.",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def clear_active_project() -> Response:
    """Clear the active project and reload settings."""
    from ghsci.settings import reload_settings

    # Clear active project
    try:
        set_active_project(None)
        logger.info("Active project cleared successfully")
    except Exception as e:
        logger.error(f"Failed to clear active project: {e}")
        raise HTTPException(
            status_code=500, detail=f"Failed to clear active project metadata: {str(e)}"
        )

    reload_settings()

    return Response(status_code=status.HTTP_204_NO_CONTENT)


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
    return {
        "name": project_name,
        "config": project_relative(cfg) if cfg.exists() else str(cfg),
        "exists": exists,
    }


@router.get(
    "/projects/{project_name}/region/bounds",
    response_model=BoundsResponse,
    summary="Resolve region bounds",
    description="Resolves and returns the bounding box for a project's region. "
    "For 'place' and 'file' types, this resolves the actual bounds. "
    "For 'bounds' type, returns the configured bounds directly.",
)
async def get_project_region_bounds(project_name: str) -> BoundsResponse:
    """Resolve region bounds from project config."""
    from ghsci.spatial.region.RegionFactory import RegionFactory

    projects_root = get_projects_root()
    project_dir = projects_root / project_name
    config_path = project_dir / "config.yaml"

    if not config_path.exists():
        raise HTTPException(
            status_code=404, detail=f"Project '{project_name}' config.yaml not found"
        )

    try:
        with open(config_path, "r") as f:
            config = yaml.safe_load(f)

        region_cfg = config.get("region", {})
        if not region_cfg:
            raise HTTPException(
                status_code=400, detail="Project config has no region defined"
            )

        # Resolve region using RegionFactory (resolve relative region.file paths relative to project dir)
        projects_root = get_projects_root()
        project_dir = projects_root / project_name
        region_obj = RegionFactory.from_settings(region_cfg, base_dir=project_dir)
        minx, miny, maxx, maxy = region_obj.bounds

        return BoundsResponse(west=minx, south=miny, east=maxx, north=maxy)
    except FileNotFoundError:
        raise HTTPException(
            status_code=404, detail=f"Project '{project_name}' not found"
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            f"Failed to resolve region bounds for project '{project_name}': {e}"
        )
        raise HTTPException(
            status_code=500, detail=f"Failed to resolve region bounds: {str(e)}"
        )


@router.delete(
    "/projects/{project_name}",
    summary="Delete a project",
    description="Deletes a project directory and all its contents. Cannot delete the active project.",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_project(project_name: str) -> Response:
    """Delete a project directory and all its contents."""
    root = get_projects_root()
    project_dir = root / project_name

    # Safety check: don't delete if it's the active project
    active_name = get_active_project_name()
    if active_name == project_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot delete the active project '{project_name}'. Please switch to another project first or clear the active project.",
        )

    # Safety check: don't delete the example project
    if is_example_project(project_name):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot delete the example project. This is a system project required for demonstration purposes.",
        )

    # Check if project exists in database (before any deletion)
    try:
        async with ProjectsService() as svc:
            if not await svc.name_exists(project_name):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Project '{project_name}' not found in database",
                )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "Failed to check project existence in database for '%s': %s",
            project_name,
            exc,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to check project existence: {str(exc)}",
        ) from exc

    # Delete filesystem directory first
    if project_dir.exists() and project_dir.is_dir():
        logger.info("Deleting filesystem for project '%s'", project_name)
        try:
            shutil.rmtree(project_dir)
            logger.info("Filesystem deleted for project '%s'", project_name)
        except PermissionError as exc:
            logger.error(
                "Permission denied while deleting filesystem for project '%s': %s",
                project_name,
                exc,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission denied: Cannot delete project directory '{project_name}'. {str(exc)}",
            ) from exc
        except Exception as exc:
            logger.error(
                "Failed to delete filesystem for project '%s': %s",
                project_name,
                exc,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to delete project directory: {str(exc)}",
            ) from exc

    # Delete from database (only if FS deletion succeeded or no FS existed)
    try:
        async with ProjectsService() as svc:
            await svc.delete_project(project_name)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning(
            "Filesystem deleted for project '%s' but database delete failed. Orphaned DB row may exist.",
            project_name,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete project from database. Filesystem was deleted but database operation failed: {str(exc)}",
        ) from exc

    logger.info("Project '%s' deleted successfully", project_name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/projects/{project_name}/select",
    summary="Select active project",
    description="Sets the active project and persists it to metadata.",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def select_active_project(project_name: str) -> Response:
    # Validate existence of project directory and config.yaml
    projects_root = get_projects_root()
    project_dir = projects_root / project_name
    config_path = project_dir / "config.yaml"

    if not project_dir.exists() or not project_dir.is_dir():
        raise HTTPException(
            status_code=404, detail=f"Project '{project_name}' does not exist"
        )
    if not config_path.exists():
        raise HTTPException(
            status_code=400,
            detail=f"Project '{project_name}' is missing config.yaml",
        )

    # Look up project UUID from name
    from ghsci.settings.loader import get_project_id_by_name

    project_id = get_project_id_by_name(project_name)
    if not project_id:
        # If project exists on filesystem but not in DB, create a minimal DB entry only.
        # IMPORTANT: do not call ProjectsService.create_project() here because it creates
        # filesystem layout and would fail when the directory already exists.
        import uuid

        from ghsci.db.conn import execute_write

        new_id = str(uuid.uuid4())
        try:
            execute_write(
                """
                INSERT INTO projects (id, name, description, created_at)
                VALUES (?, ?, ?, now())
                ON CONFLICT (name) DO NOTHING
                """,
                (
                    new_id,
                    project_name,
                    f"Auto-created entry for existing filesystem project '{project_name}'",
                ),
            )
        except Exception:
            # Non-fatal: if the table/schema differs in tests or DB state, we'll fall back to a lookup below.
            pass

        # Retrieve the actual id (if conflict occurred, use the existing row)
        project_id = get_project_id_by_name(project_name) or new_id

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
    try:
        set_active_project(project_id)
        logger.info(f"Active project set to '{project_name}' (ID: {project_id})")
    except Exception as e:
        logger.error(f"Failed to set active project to '{project_name}': {e}")
        raise HTTPException(
            status_code=500, detail=f"Failed to save active project metadata: {str(e)}"
        )

    from ghsci.settings import reload_settings

    # Clear all caches and reload settings to ensure fresh config path
    reload_settings()

    # Verify the new config path after reload
    from ghsci.settings.loader import get_config_path

    new_config_path = get_config_path()

    # Debug logging
    logger.info(f"Project switched: '{project_name}' (ID: {project_id})")
    logger.debug(f"Project directory: {project_dir}")
    logger.debug(f"Old config path: {config_path}")
    logger.debug(f"New config path: {new_config_path}")
    logger.debug(f"Config path updated: {config_path != new_config_path}")

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@admin.get(
    "/projects/filesystem",
    summary="Filesystem scan diagnostics",
    description="Lists project directories under projects_root that contain a config.yaml (non-authoritative).",
)
async def admin_list_filesystem_projects():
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
                    items.append({"name": child.name, "config": project_relative(cfg)})
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to list filesystem projects: {e}"
        )
    return items


@admin.post(
    "/projects/reconcile/prune",
    summary="Prune orphaned DB project rows (no matching filesystem)",
    description="Deletes DB rows where the corresponding project directory/config is missing. Supports dry_run.",
)
async def admin_prune_orphaned(dry_run: bool = False):
    try:
        async with ProjectsService() as svc:
            result = await svc.prune_orphaned_db_rows(dry_run=dry_run)
            return result
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to prune orphaned rows: {e}"
        )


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
    kind: str = Form(
        ..., description="File kind: region, osm, pois, population, sample_points"
    ),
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
        "sample_points": {
            "extensions": {".gpkg", ".geojson", ".json", ".parquet"},
            "target_dir": "data/sampling",
            "max_size": 100 * 1024 * 1024,  # 100MB
        },
    }

    if kind not in kind_config:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid kind '{kind}'. Must be one of: {list(kind_config.keys())}",
        )

    config = kind_config[kind]

    # Validate file extension (handle multi-suffix like .osm.pbf)
    original_name = (file.filename or "").lower()
    if original_name.endswith(".osm.pbf"):
        file_ext = ".osm.pbf"
    else:
        file_ext = Path(original_name).suffix.lower()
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
        candidate = safe_path_component(filename)
        if not candidate:
            safe_filename = f"upload_{uuid.uuid4().hex[:8]}{file_ext}"
        else:
            # Enforce allowed extension for overrides (preserve validated file_ext)
            candidate_lower = candidate.lower()
            if file_ext == ".osm.pbf":
                if not candidate_lower.endswith(file_ext):
                    candidate = f"{candidate}{file_ext}"
            else:
                if Path(candidate_lower).suffix != file_ext:
                    candidate = f"{candidate}{file_ext}"
            safe_filename = candidate
    else:
        # Use original filename or generate one
        original_name = file.filename or f"upload_{uuid.uuid4().hex[:8]}"
        safe_filename = (
            safe_path_component(original_name)
            or f"upload_{uuid.uuid4().hex[:8]}{file_ext}"
        )

    # Resolve destination path (overwrite if exists)
    target_path = target_dir / safe_filename
    # Ensure no path traversal
    if not is_safe_child(project_dir, target_path):
        raise HTTPException(status_code=400, detail="Invalid target path")

    # Stream upload to disk with size enforcement to avoid loading into memory
    bytes_written = 0
    tmp_path = target_path.with_suffix(target_path.suffix + ".tmp")
    try:
        with tmp_path.open("wb") as tmp_file:
            while True:
                chunk = await file.read(1024 * 1024)  # 1MB
                if not chunk:
                    break
                bytes_written += len(chunk)
                if bytes_written > config["max_size"]:
                    raise HTTPException(
                        status_code=413,
                        detail=(
                            f"File too large. Maximum size for {kind} files: "
                            f"{config['max_size']} bytes"
                        ),
                    )
                tmp_file.write(chunk)
        os.replace(tmp_path, target_path)
    except HTTPException:
        try:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    except Exception as e:
        try:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"Failed to save file: {str(e)}")

    # Return project-relative path
    relative_path = target_path.relative_to(project_dir)
    return {
        "path": str(relative_path),
        "size": bytes_written,
        "filename": safe_filename,
    }
