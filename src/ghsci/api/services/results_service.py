"""Results service layer."""

import json
import os
from pathlib import Path
from typing import Any, Dict, List

from ghsci.api.models import ResultItem
from ghsci.api.services.jobs_service import JobsService
from ghsci.settings import settings
from ghsci.settings.loader import get_active_project, get_projects_root


class ResultsService:
    """Service for managing results."""

    def __init__(self):
        self.jobs_service = JobsService()

    def _get_file_type(self, file_ext: str) -> str:
        """Map file extension to descriptive type name."""
        type_mapping = {
            "tif": "geotiff",
            "tiff": "geotiff",
            "parquet": "parquet",
            "json": "json",
            "csv": "csv",
            "shp": "shapefile",
            "gpkg": "geopackage",
        }
        return type_mapping.get(file_ext.lower(), file_ext)

    def _is_result_in_current_project(self, result_path: str) -> bool:
        """Check if a result belongs to the current active project."""
        try:
            from ghsci.settings.loader import (
                get_active_project,
                get_active_project_name,
            )

            project_id = get_active_project()
            if not project_id:
                return True

            # Get project name to construct path
            project_name = get_active_project_name()
            if not project_name:
                return True

            projects_root = get_projects_root()
            current_project_dir = projects_root / project_name

            result_path_obj = Path(result_path).resolve()
            current_project_dir_obj = current_project_dir.resolve()

            return result_path_obj.is_relative_to(current_project_dir_obj)
        except Exception:
            return True

    async def list_results(self) -> List[ResultItem]:
        """List all results from completed jobs."""
        results = []
        try:
            # Get all completed jobs
            jobs = await self.jobs_service.list_jobs()
            completed_jobs = [
                job
                for job in jobs
                if getattr(job, "status", None) == "completed"
                and getattr(job, "outputs", None)
            ]

            for job in completed_jobs:
                job_outputs = getattr(job, "outputs", {}) or {}
                for output_type, output_path in job_outputs.items():
                    if os.path.exists(output_path):
                        # Only include results from the current active project
                        if not self._is_result_in_current_project(output_path):
                            continue

                        # Extract file extension
                        file_ext = Path(output_path).suffix.lstrip(".") or "unknown"

                        results.append(
                            ResultItem(
                                job_id=getattr(job, "id", "unknown"),
                                name=f"{getattr(job, 'indicator_id', 'unknown')}_result_{output_type}",
                                path=output_path,
                                ext=file_ext,
                                type=self._get_file_type(
                                    file_ext
                                ),  # Use file extension as type
                                metadata=await self.get_result_metadata(output_path),
                                modifiedAt=getattr(job, "createdAt", None),
                            )
                        )
        except Exception:
            # Return empty list on any error
            pass

        return results

    async def get_job_results(self, job_id: str) -> List[ResultItem]:
        """Get results for a specific job."""
        results = []
        try:
            job = await self.jobs_service.get_job(job_id)
            if getattr(job, "status", None) == "completed" and getattr(
                job, "outputs", None
            ):
                job_outputs = getattr(job, "outputs", {}) or {}
                for output_type, output_path in job_outputs.items():
                    if os.path.exists(output_path):
                        # Only include results from the current active project
                        if not self._is_result_in_current_project(output_path):
                            continue

                        # Extract file extension
                        file_ext = Path(output_path).suffix.lstrip(".") or "unknown"

                        results.append(
                            ResultItem(
                                job_id=getattr(job, "id", "unknown"),
                                name=f"{getattr(job, 'indicator_id', 'unknown')}_result_{output_type}",
                                path=output_path,
                                ext=file_ext,
                                type=self._get_file_type(
                                    file_ext
                                ),  # Use file extension as type
                                metadata=await self.get_result_metadata(output_path),
                                modifiedAt=getattr(job, "createdAt", None),
                            )
                        )
        except Exception:
            # Return empty list on any error
            pass

        return results

    async def get_result_metadata(self, result_path: str) -> Dict[str, Any]:
        """Get metadata for a specific result."""
        metadata = {"file_size": 0, "format": "unknown", "created": None}

        try:
            path = Path(result_path)
            if path.exists():
                stat = path.stat()
                metadata["file_size"] = stat.st_size
                metadata["format"] = path.suffix.lstrip(".")
                metadata["created"] = stat.st_ctime

                # Try to read additional metadata from specific formats
                if path.suffix == ".json":
                    try:
                        with open(path, "r") as f:
                            data = json.load(f)
                            if isinstance(data, dict):
                                metadata.update(data.get("metadata", {}))
                    except (json.JSONDecodeError, IOError):
                        pass

        except (OSError, IOError):
            pass

        return metadata
