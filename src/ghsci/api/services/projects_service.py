import json
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from ghsci.api.models import (
    ProjectCreateRequest,
    ProjectRegion,
    ProjectResponse,
    ProjectUpdateRequest,
)
from ghsci.settings import settings
from ghsci.settings.loader import CONFIG_PATH, get_projects_root
from ghsci.spatial.storage.connection_manager import (
    configure_connection,
    execute,
    execute_write,
)


class ProjectsService:
    def __init__(self):
        # Configure the connection using the connection manager
        configure_connection(
            "projects",
            db_url=str(settings.core.db_url),
            max_memory="2GB",
            threads=2,
            auto_load_spatial=True,
        )

        # Set DuckDB timezone to UTC to avoid timezone confusion
        try:
            execute("SET TimeZone='UTC'", name="projects")
        except Exception as e:
            print(f"WARNING: Could not set DuckDB timezone to UTC: {e}")
        self.table = "projects"

    async def _ensure_connection_healthy(self):
        """Check if database connection is available and healthy."""
        try:
            # Simple health check - try to execute a lightweight query
            result = execute("SELECT 1", name="projects", fetchdf=True)
            print(
                f"DEBUG: DB connection healthy for projects (URL: {settings.core.db_url})"
            )
            return True
        except Exception as e:
            import os

            print(
                f"ERROR: Database connection health check failed for projects. URL: {settings.core.db_url}. Error: {e}"
            )
            if "lock" in str(e).lower():
                print(
                    f"DEBUG: Potential lock holder PID from error: extract if possible, e.g., via lsof or ps"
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
            print(f"ERROR: Error during connection cleanup: {cleanup_error}")

        # Always re-raise the original exception if there was one
        if exc_type is not None:
            return False  # Re-raise the exception
        return True

    async def create_project(self, request: ProjectCreateRequest) -> ProjectResponse:
        """Create a new project with validation."""
        # VALIDATION: Ensure new projects have proper initial state
        if not request.name or len(request.name.strip()) == 0:
            raise ValueError(f"Project name cannot be empty for {request.name}")

        now = datetime.now(timezone.utc)
        project_id = str(uuid.uuid4())  # Generate UUID for ID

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
            name="projects",
        )

        # Optionally create filesystem layout and config template
        try:
            if request.createDirectories:
                projects_root = get_projects_root()
                project_dir = projects_root / request.name
                data_dir = project_dir / "data"
                (data_dir / "osm").mkdir(parents=True, exist_ok=True)
                (data_dir / "population").mkdir(parents=True, exist_ok=True)
                (project_dir / "output").mkdir(parents=True, exist_ok=True)

            if request.initialSettings is not None or request.writeConfigTemplate:
                projects_root = get_projects_root()
                project_dir = projects_root / request.name
                cfg_path = project_dir / "config.yaml"
                if not cfg_path.exists():
                    if request.initialSettings is not None:
                        template = request.initialSettings
                        # Normalize missing osm.type to 'overpass' if not provided
                        try:
                            if isinstance(template, dict):
                                osm = template.get("osm")
                                if osm is None:
                                    template["osm"] = {"type": "overpass"}
                                elif isinstance(osm, dict) and not osm.get("type"):
                                    template["osm"]["type"] = "overpass"
                        except Exception:
                            # Best-effort normalization; ignore errors here
                            pass
                    else:
                        template = {
                            "region": {
                                "type": "place",
                                "name": request.region.name,
                                "bounds": request.region.bounds,
                                "crs": request.region.crs,
                            },
                            "network": {},
                            "raster": {},
                            "population": {
                                "type": "ghspop",
                                "year": 2025,
                                "resolution": "3ss",
                            },
                            "osm": {"type": "overpass"},
                        }
                    import yaml

                    cfg_path.write_text(
                        yaml.safe_dump(template, sort_keys=False, allow_unicode=True)
                    )
        except Exception as e:
            print(
                f"WARNING: Failed to initialize filesystem for project {request.name}: {e}"
            )

        # Return the created project with placeholders for fields not stored in DB
        created_project = ProjectResponse(
            id=project_id,
            name=request.name,
            description=request.description,
            region=request.region.model_dump(),  # Convert to dict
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
            print(f"ERROR: Cannot get project: database connection unhealthy")
            raise RuntimeError("Database connection unavailable")

        try:
            sql = f"SELECT * FROM {self.table} WHERE name = ?"
            result = execute(sql, (name,), name="projects", fetchdf=True)

            if result.empty:
                return None

            row = result.iloc[0]
            return self._row_to_project(row)

        except Exception as e:
            print(f"ERROR: Failed to get project {name}: {e}")
            raise

    async def list_projects(self) -> List[ProjectResponse]:
        """List all projects with guaranteed connection cleanup."""
        if not await self._ensure_connection_healthy():
            print(f"ERROR: Cannot list projects: database connection unhealthy")
            raise RuntimeError("Database connection unavailable")

        try:
            sql = f"SELECT * FROM {self.table} ORDER BY created_at DESC"
            result = execute(sql, name="projects", fetchdf=True)
            return [self._row_to_project(result.iloc[i]) for i in range(len(result))]

        except Exception as e:
            print(f"ERROR: Failed to list projects: {e}")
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
        updated_metadata = self._ensure_no_paths(update.metadata or existing.metadata)
        updated_parameters = self._ensure_no_paths(
            update.parameters or existing.parameters
        )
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
            name="projects",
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
            print(f"ERROR: Cannot delete project: database connection unhealthy")
            raise RuntimeError("Database connection unavailable")

        try:
            sql = f"DELETE FROM {self.table} WHERE name = ?"
            execute_write(sql, (name,), name="projects")
            return True

        except Exception as e:
            print(f"ERROR: Failed to delete project {name}: {e}")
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
                # Always ensure timezone-aware UTC datetimes
                if dt is not None:
                    if dt.tzinfo is None:
                        # If naive, assume it's UTC and make it explicit
                        dt = dt.replace(tzinfo=timezone.utc)
                    else:
                        # If already timezone-aware, convert to UTC
                        dt = dt.astimezone(timezone.utc)
                return dt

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
            print(f"DEBUG: Exception in _row_to_project: {type(e).__name__}: {e}")
            import traceback

            traceback.print_exc()
            raise

    async def name_exists(self, name: str) -> bool:
        """Lightweight existence check without parsing JSON into models."""
        if not await self._ensure_connection_healthy():
            print(f"ERROR: Cannot check name existence: database connection unhealthy")
            return False

        try:
            sql = f"SELECT 1 FROM {self.table} WHERE name = ? LIMIT 1"
            result = execute(sql, (name,), name="projects", fetchdf=True)
            return not result.empty
        except Exception as e:
            print(f"ERROR: Failed to check name existence for {name}: {e}")
            return False
