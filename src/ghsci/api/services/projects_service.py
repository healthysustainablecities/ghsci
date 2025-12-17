import json
import logging
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from ghsci.api.models import (
    BoundsProjectRegionInput,
    FileProjectRegionInput,
    PlaceProjectRegionInput,
    ProjectCreateRequest,
    ProjectRegion,
    ProjectResponse,
    ProjectUpdateRequest,
)
from ghsci.api.utils.datetime_utils import as_aware_utc
from ghsci.api.utils.project_init import scaffold_project
from ghsci.api.utils.serialization import ensure_jsonable
from ghsci.db.conn import execute_read, execute_write
from ghsci.settings.core_config import CoreConfig
from ghsci.settings.loader import get_projects_root


class ProjectsService:
    def __init__(self):
        self._logger = logging.getLogger(__name__)
        self.table = "projects"
        # Ensure optional columns exist (duckdb supports IF NOT EXISTS)
        try:
            execute_write(
                "ALTER TABLE projects ADD COLUMN IF NOT EXISTS status TEXT",
            )
            execute_write(
                "ALTER TABLE projects ADD COLUMN IF NOT EXISTS config_dir TEXT",
            )
            execute_write(
                "ALTER TABLE projects ADD COLUMN IF NOT EXISTS health TEXT",
            )
        except Exception as e:
            self._logger.debug(f"Could not ensure optional columns: {e}")

    async def _ensure_connection_healthy(self):
        """Check if database connection is available and healthy."""
        try:
            core = CoreConfig()
            # Simple health check - try to execute a lightweight query
            result = execute_read("SELECT 1")
            self._logger.debug(
                f"DB connection healthy for projects (URL: {core.db_url})"
            )
            return True
        except Exception as e:
            import os

            self._logger.error(
                f"Database connection health check failed for projects. URL: {CoreConfig().db_url}. Error: {e}"
            )
            if "lock" in str(e).lower():
                self._logger.debug(
                    "Potential lock holder PID from error: extract if possible, e.g., via lsof or ps"
                )
            return False

    def _ensure_no_paths(self, obj):
        """Recursively convert any Path objects to strings to avoid DuckDB errors."""
        if isinstance(obj, dict):
            return {k: self._ensure_no_paths(v) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [self._ensure_no_paths(item) for item in obj]
        elif hasattr(
            obj, "__fspath__"
        ):  # Check if it's a path-like object (Path, str, etc.)
            return str(obj)
        else:
            return obj

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """GUARANTEED cleanup - always called even on exceptions."""
        try:
            # Force cleanup any active connections
            if hasattr(self, "_active_connection"):
                self._active_connection.close()
                self._active_connection = None
        except Exception as cleanup_error:
            # Log cleanup errors but don't suppress the original exception
            self._logger.error(f"Error during connection cleanup: {cleanup_error}")

        # Always re-raise the original exception if there was one
        if exc_type is not None:
            return False  # Re-raise the exception
        return True

    async def create_project(self, request: ProjectCreateRequest) -> ProjectResponse:
        """Create a new project with validation."""
        now = datetime.now(timezone.utc)
        project_id = str(uuid.uuid4())  # Generate UUID for ID

        projects_root = get_projects_root()
        base_root = projects_root.resolve()
        project_dir = projects_root / request.name

        project_path = project_dir.resolve()
        try:
            project_path.relative_to(base_root)
        except ValueError as exc:
            raise ValueError(
                f"Project path '{project_path}' is outside of the projects root"
            ) from exc

        if project_dir.exists():
            raise ValueError(f"Project '{request.name}' already exists.")

        # Use minimal schema - only store id, name, description, created_at
        sql = f"""
        INSERT INTO {self.table} (
            id, name, description, created_at
        ) VALUES (?, ?, ?, ?)
        """
        execute_write(
            sql,
            (
                project_id,
                request.name,
                request.description,
                now,
            ),
        )

        # Create filesystem layout and config template
        try:
            scaffold_project(project_dir, request)
        except PermissionError:
            raise
        except Exception as exc:
            self._logger.error(
                "Failed to initialize filesystem for project %s: %s",
                request.name,
                exc,
            )
            raise RuntimeError(
                f"Failed to initialize filesystem for project {request.name}"
            ) from exc

        # Return the created project with placeholders for fields not stored in DB
        # Derive region from config for ProjectResponse
        region_data = request.config["region"].copy()
        # Ensure required fields have defaults
        region_data.setdefault("name", request.name)
        region_data.setdefault("crs", "EPSG:4326")
        region_type = region_data.get("type")

        if region_type == "bounds":
            region_input = BoundsProjectRegionInput(**region_data)
            # For bounds type, we can directly create ProjectRegion
            region = ProjectRegion(
                name=region_input.name,
                crs=region_input.crs,
                bounds=region_input.bounds,
                geometry=None,  # Bounds type doesn't have geometry
            )
        elif region_type == "file":
            region_input = FileProjectRegionInput(**region_data)
            # For file type, use bounds from data if available, otherwise placeholder
            bounds = region_data.get("bounds", [-180, -90, 180, 90])
            region = ProjectRegion(
                name=region_input.name,
                crs=region_input.crs,
                bounds=bounds,
                geometry=None,
            )
        elif region_type == "place":
            region_input = PlaceProjectRegionInput(**region_data)
            # For place type, use bounds from data if available, otherwise placeholder
            bounds = region_data.get("bounds", [-180, -90, 180, 90])
            region = ProjectRegion(
                name=region_input.name,
                crs=region_input.crs,
                bounds=bounds,
                geometry=None,
            )
        else:
            raise ValueError(f"Invalid region type: {region_type}")

        created_project = ProjectResponse(
            id=project_id,
            name=request.name,
            description=request.description,
            region=region.model_dump(),  # Convert to dict
            indicators=request.indicators,
            tags=request.tags or [],
            metadata=request.metadata or {},
            parameters=request.parameters or {},
            createdAt=now,
        )
        return created_project

    async def get_project(self, name: str) -> Optional[ProjectResponse]:
        """Get project by name with guaranteed connection cleanup."""
        if not await self._ensure_connection_healthy():
            self._logger.error("Cannot get project: database connection unhealthy")
            raise RuntimeError("Database connection unavailable")

        try:
            sql = f"SELECT * FROM {self.table} WHERE name = ?"
            result = execute_read(sql, (name,))

            if result.empty:
                return None

            row = result.iloc[0]
            return self._row_to_project(row)

        except Exception as e:
            self._logger.error(f"Failed to get project {name}: {e}")
            raise

    async def list_projects(self) -> List[ProjectResponse]:
        """List all projects with guaranteed connection cleanup."""
        if not await self._ensure_connection_healthy():
            self._logger.error("Cannot list projects: database connection unhealthy")
            raise RuntimeError("Database connection unavailable")

        try:
            sql = f"SELECT * FROM {self.table} ORDER BY created_at DESC"
            result = execute_read(sql)
            return [self._row_to_project(result.iloc[i]) for i in range(len(result))]

        except Exception as e:
            self._logger.error(f"Failed to list projects: {e}")
            raise

    async def update_project(
        self, name: str, update: ProjectUpdateRequest
    ) -> Optional[ProjectResponse]:
        """Update project with validation for partial updates."""
        # VALIDATION: Ensure at least one field to update
        if not any(
            [
                update.description is not None,
                update.region is not None,
                update.indicators is not None,
                update.tags is not None,
                update.metadata is not None,
                update.parameters is not None,
            ]
        ):
            raise ValueError(f"No fields to update for project {name}")

        # Get existing project first
        existing = await self.get_project(name)
        if not existing:
            return None

        # Merge updates
        updated_description = (
            update.description
            if update.description is not None
            else existing.description
        )
        updated_region = (
            update.region.model_dump()
            if update.region is not None
            else existing.region.model_dump()
        )
        updated_indicators = (
            update.indicators if update.indicators is not None else existing.indicators
        )
        updated_tags = update.tags if update.tags is not None else existing.tags
        updated_metadata = ensure_jsonable(update.metadata or existing.metadata)
        updated_parameters = ensure_jsonable(update.parameters or existing.parameters)
        updated_modified_at = datetime.now(timezone.utc)

        safe_metadata = json.dumps(updated_metadata)
        safe_parameters = json.dumps(updated_parameters)
        safe_tags = json.dumps(updated_tags)

        sql = f"""
        UPDATE {self.table} SET
            description=?, region=?, indicators=?, tags=?, metadata=?, parameters=?, created_at=created_at
        WHERE name=?
        """
        execute_write(
            sql,
            (
                updated_description,
                json.dumps(updated_region),
                json.dumps(updated_indicators),
                safe_tags,
                safe_metadata,
                safe_parameters,
                name,
            ),
        )

        # Return updated project
        updated_project = ProjectResponse(
            name=name,
            description=updated_description,
            region=ProjectRegion(**updated_region),
            indicators=updated_indicators,
            tags=updated_tags,
            metadata=updated_metadata,
            parameters=updated_parameters,
            createdAt=existing.createdAt,
        )
        return updated_project

    async def delete_project(self, name: str) -> bool:
        """Delete project with guaranteed connection cleanup."""
        if not await self._ensure_connection_healthy():
            self._logger.error("Cannot delete project: database connection unhealthy")
            raise RuntimeError("Database connection unavailable")

        try:
            sql = f"DELETE FROM {self.table} WHERE name = ?"
            execute_write(sql, (name,))
            return True

        except Exception as e:
            self._logger.error(f"Failed to delete project {name}: {e}")
            raise

    def _row_to_project(self, row) -> ProjectResponse:
        """Convert database row to ProjectResponse model."""

        def convert_value(value):
            """Convert pandas types to Python types."""
            from datetime import datetime, timezone

            import numpy as np
            import pandas as pd

            # Handle pandas NaT (Not a Time)
            if pd.isna(value):
                return None

            # Handle pandas Timestamp
            if hasattr(value, "to_pydatetime"):
                dt = value.to_pydatetime()
                return as_aware_utc(dt)

            # Handle numpy types
            if isinstance(value, np.floating):
                return float(value)
            if isinstance(value, np.integer):
                return int(value)

            # Return as-is for other types (str, None, etc.)
            return value

        try:
            # Provide placeholder values for fields not stored in DB
            return ProjectResponse(
                id=str(row["id"]),
                name=row["name"],
                description=row["description"],
                region=ProjectRegion(
                    name=row["name"], bounds=[0.0, 0.0, 1.0, 1.0], crs="EPSG:4326"
                ).model_dump(),  # Convert to dict
                indicators=[],
                tags=[],
                metadata={},
                parameters={},
                createdAt=convert_value(row["created_at"]),
            )
        except Exception as e:
            self._logger.debug(f"Exception in _row_to_project: {type(e).__name__}: {e}")
            import traceback

            self._logger.debug(traceback.format_exc())
            raise

    async def name_exists(self, name: str) -> bool:
        """Lightweight existence check without parsing JSON into models."""
        if not await self._ensure_connection_healthy():
            self._logger.error(
                "Cannot check name existence: database connection unhealthy"
            )
            return False

        try:
            sql = f"SELECT 1 FROM {self.table} WHERE name = ? LIMIT 1"
            result = execute_read(sql, (name,))
            return not result.empty
        except Exception as e:
            self._logger.error(f"Failed to check name existence for {name}: {e}")
            return False

    # ---------------- Health & Listing ----------------
    def _compute_health(self, name: str) -> str:
        from ghsci.settings.loader import get_projects_root
        from ghsci.utils.paths import project_relative

        try:
            root = get_projects_root()
            project_dir = root / name
            if not project_dir.exists() or not project_dir.is_dir():
                return "MISSING_DIR"
            cfg = project_dir / "config.yaml"
            if not cfg.exists():
                return "MISSING_CONFIG"
            return "OK"
        except Exception:
            return "MISSING_DIR"

    async def list_projects_db(self) -> list[dict]:
        """List projects from DB with timezone-aware UTC timestamps."""
        rows: list[dict] = []
        try:
            df = execute_read(
                f"SELECT id, name, description, created_at FROM {self.table}"
            )
            for _, r in df.iterrows():
                name = str(r["name"]) if "name" in df.columns else str(r[1])

                # Convert timestamp to timezone-aware UTC for consistency with API responses
                created_at = r.get("created_at")
                if created_at is not None:
                    # Handle pandas Timestamp objects
                    if hasattr(created_at, "to_pydatetime"):
                        dt = created_at.to_pydatetime()
                        created_at = as_aware_utc(dt)
                    elif isinstance(created_at, datetime):
                        created_at = as_aware_utc(created_at)

                rows.append(
                    {
                        "id": str(r["id"]),
                        "name": name,
                        "description": r.get("description", ""),
                        "createdAt": created_at,
                    }
                )
        except Exception as e:
            self._logger.error(f"Failed to list projects from DB: {e}")
        return rows

    async def prune_orphaned_db_rows(self, dry_run: bool = False) -> dict:
        affected: list[str] = []
        try:
            df = execute_read(f"SELECT id, name FROM {self.table}")
            for _, r in df.iterrows():
                name = str(r["name"]) if "name" in df.columns else str(r[1])
                health = self._compute_health(name)
                if health in ("MISSING_DIR", "MISSING_CONFIG"):
                    affected.append(str(r["id"]))
            if not dry_run and affected:
                # Delete by ids
                execute_write(
                    f"DELETE FROM {self.table} WHERE id IN ({','.join(['?']*len(affected))})",
                    tuple(affected),
                )
            return {
                "deleted": [] if dry_run else affected,
                "would_delete": affected if dry_run else [],
            }
        except Exception as e:
            self._logger.error(f"Failed to prune orphaned rows: {e}")
            return {"deleted": [], "would_delete": []}
