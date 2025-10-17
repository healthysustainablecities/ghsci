"""Results service layer."""

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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

    async def list_latest(
        self,
        *,
        limit_per_indicator: int = 1,
        indicator_id: Optional[str] = None,
    ) -> List[ResultItem]:
        """Return the latest successful result(s) per indicator for the active project.

        Args:
            limit_per_indicator: number of recent results to return per indicator (default 1)
            indicator_id: optional filter to a single indicator id

        Returns:
            List[ResultItem] limited to latest per indicator
        """
        print(
            f"🔍 ResultsService.list_latest called with limit_per_indicator={limit_per_indicator}, indicator_id={indicator_id}"
        )

        # Helper to pick a stable artifact (path, ext, type)
        def _pick_artifact(outputs: Dict[str, str]) -> Optional[Tuple[str, str, str]]:
            if not outputs:
                return None
            # Prefer common geospatial formats in a fixed priority
            priority = ["geotiff", "edges_parquet", "parquet", "json"]
            # Try priority by key name, then fallback to first sorted key
            for key in priority:
                for k, v in outputs.items():
                    if key in k:
                        p = Path(v)
                        ext = p.suffix.lstrip(".") or "unknown"
                        type_name = self._get_file_type(ext)
                        return str(p), ext, type_name
            k = sorted(outputs.keys())[0]
            p = Path(outputs[k])
            ext = p.suffix.lstrip(".") or "unknown"
            type_name = self._get_file_type(ext)
            return str(p), ext, type_name

        try:
            jobs = await self.jobs_service.list_jobs()
            print(f"🔍 Found {len(jobs)} total jobs")

            # Filter to completed with outputs
            jobs = [
                j
                for j in jobs
                if getattr(j, "status", None) == "completed"
                and getattr(j, "outputs", None)
                and (
                    indicator_id is None
                    or getattr(j, "indicator_id", None) == indicator_id
                )
            ]
            print(f"🔍 Found {len(jobs)} completed jobs with outputs")

            # Group by indicator_id
            by_indicator: Dict[str, List[Any]] = {}
            for j in jobs:
                ind = getattr(j, "indicator_id", None) or "unknown"
                by_indicator.setdefault(ind, []).append(j)
            print(f"🔍 Grouped by indicator: {list(by_indicator.keys())}")

            results: List[ResultItem] = []

            # Load indicator names (best-effort)
            indicator_name_map: Dict[str, str] = {}
            try:
                from ghsci.spatial.indicators.registry import get_indicator_schema

                for ind in by_indicator.keys():
                    try:
                        schema = get_indicator_schema(ind)
                        indicator_name_map[ind] = schema.name
                    except Exception:
                        indicator_name_map[ind] = ind
            except Exception:
                # Fallback: use ids as names
                indicator_name_map = {ind: ind for ind in by_indicator.keys()}

            for ind, lst in by_indicator.items():
                print(f"🔍 Processing indicator {ind} with {len(lst)} jobs")
                # Sort descending by finishedAt to get latest first
                lst_sorted = sorted(
                    lst,
                    key=lambda x: (
                        getattr(x, "finishedAt", None)
                        or getattr(x, "modifiedAt", None)
                        or getattr(x, "createdAt", None)
                    ),
                    reverse=True,
                )
                take = lst_sorted[: max(1, int(limit_per_indicator))]
                print(f"🔍 Taking {len(take)} jobs for indicator {ind}")
                for j in take:
                    outputs = getattr(j, "outputs", {}) or {}
                    print(f"🔍 Job {getattr(j, 'id', 'unknown')} outputs: {outputs}")
                    picked = _pick_artifact(outputs)
                    if not picked:
                        print(
                            f"🔍 No artifact picked for job {getattr(j, 'id', 'unknown')}"
                        )
                        continue
                    path, ext, type_name = picked
                    print(f"🔍 Picked artifact: {path} (ext: {ext}, type: {type_name})")
                    # Only include results from the current active project
                    if not self._is_result_in_current_project(path):
                        print(f"🔍 Artifact {path} not in current project, skipping")
                        continue
                    if not os.path.exists(path):
                        print(f"🔍 Artifact {path} does not exist, skipping")
                        continue

                    result = ResultItem(
                        job_id=getattr(j, "id", "unknown"),
                        name=indicator_name_map.get(ind, ind),
                        path=path,
                        ext=ext,
                        type=type_name,
                        metadata=await self.get_result_metadata(path),
                        modifiedAt=getattr(j, "finishedAt", None)
                        or getattr(j, "modifiedAt", None),
                    )
                    print(f"🔍 Adding result: {result.job_id} - {result.name}")
                    results.append(result)

            print(f"🔍 Returning {len(results)} results")
            return results
        except Exception:
            return []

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
