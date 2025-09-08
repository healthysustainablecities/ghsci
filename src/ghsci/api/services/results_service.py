"""Results service layer."""

import json
import os
from pathlib import Path
from typing import Any, Dict, List

from ghsci.api.models import ResultItem
from ghsci.api.services.jobs_service import JobsService
from ghsci.settings import settings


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
