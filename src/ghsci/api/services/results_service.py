"""Results service layer."""

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ghsci.api.models import DataType, OutputArtifact, ResultItem
from ghsci.api.services.jobs_service import JobsService
from ghsci.api.services.jobs_store import JobStore
from ghsci.settings.loader import get_active_project, get_projects_root

logger = logging.getLogger(__name__)


# =============================
# Domain Exceptions (Typed)
# =============================


class ResultsServiceError(Exception):
    def __init__(self, message: str, *, diagnostics: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.diagnostics = diagnostics or {}


class InvalidJobId(ResultsServiceError):
    pass


class JobNotFound(ResultsServiceError):
    pass


class NoOutputs(ResultsServiceError):
    pass


class ResultFilesMissing(ResultsServiceError):
    pass


class DatabaseUnavailable(ResultsServiceError):
    pass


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

    def _detect_layer_type(
        self, ext: str, type_name: str, indicator_id: Optional[str] = None
    ) -> str:
        """Detect layer type (vector or raster) from indicator schema or file extension.

        Args:
            ext: File extension (e.g., "tif", "parquet")
            type_name: File type name (e.g., "geotiff", "parquet")
            indicator_id: Optional indicator ID to look up schema

        Returns:
            "vector" or "raster" (always returns one of these, never None)
        """
        # First try to get from indicator schema
        if indicator_id:
            try:
                from ghsci.spatial.indicators.registry import get_indicator_schema

                schema = get_indicator_schema(indicator_id)
                if schema.output_type:
                    # DataType enum values: "vector", "raster", "network", "table"
                    output_type_value = (
                        schema.output_type.value
                        if hasattr(schema.output_type, "value")
                        else str(schema.output_type)
                    )
                    # Map network and table to vector for layer_type
                    if output_type_value in ("vector", "network", "table"):
                        return "vector"
                    elif output_type_value == "raster":
                        return "raster"
            except Exception:
                # Fallback to file extension detection
                pass

        # Fallback: detect from file extension
        ext_lower = ext.lower()
        raster_exts = ["tif", "tiff", "geotiff", "cog"]
        vector_exts = ["gpkg", "geojson", "parquet", "shp", "json"]

        if ext_lower in raster_exts or type_name.lower() in ["geotiff", "cog"]:
            return "raster"
        if ext_lower in vector_exts or type_name.lower() in [
            "parquet",
            "geopackage",
            "shapefile",
            "json",
        ]:
            return "vector"

        # Default fallback: assume vector for unknown types
        return "vector"

    def _layer_type_from_kind(self, kind: DataType) -> str:
        """Map OutputArtifact.kind to ResultItem.layer_type ('raster' or 'vector')."""
        try:
            k = kind.value if hasattr(kind, "value") else str(kind)
        except Exception:
            k = str(kind)
        return "raster" if str(k) == "raster" else "vector"

    def _is_result_under_projects_root(self, result_path: str) -> bool:
        """Safety check: ensure a path is under the projects root."""
        try:
            root = Path(get_projects_root()).resolve()
            p = Path(result_path).resolve()
            p.relative_to(root)
            return True
        except Exception:
            return False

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
                artifacts: List[OutputArtifact] = getattr(job, "outputs", []) or []
                for a in artifacts:
                    output_path = str(getattr(a, "path", "") or "")
                    if output_path and os.path.exists(output_path):
                        file_ext = str(getattr(a, "ext", "") or "").strip() or (
                            Path(output_path).suffix.lstrip(".") or "unknown"
                        )
                        type_name = str(
                            getattr(a, "format", "") or ""
                        ).strip() or self._get_file_type(file_ext)
                        indicator_id = getattr(job, "indicator_id", "unknown")

                        # Get file metadata and stats
                        path_obj = Path(output_path)
                        metadata = await self.get_result_metadata(output_path)
                        try:
                            file_stat = path_obj.stat()
                            size_bytes = file_stat.st_size
                            modified_at = datetime.fromtimestamp(
                                file_stat.st_mtime, tz=timezone.utc
                            )
                        except (OSError, IOError):
                            size_bytes = metadata.get("file_size", 0) or None
                            modified_at = None

                        results.append(
                            ResultItem(
                                job_id=getattr(job, "id", "unknown"),
                                indicator_id=indicator_id,
                                path=output_path,
                                ext=file_ext,
                                type=type_name,
                                layer_type=self._layer_type_from_kind(a.kind),
                                metadata=metadata,
                                sizeBytes=size_bytes,
                                modifiedAt=modified_at,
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
        # removed verbose debug print

        # Helper to pick a stable artifact (path, ext, type)
        def _pick_artifact(artifacts: List[OutputArtifact]) -> Optional[OutputArtifact]:
            if not artifacts:
                return None
            # Prefer common geospatial formats in a fixed priority
            priority = ["geotiff", "edges_parquet", "parquet", "json"]
            for pref in priority:
                for a in artifacts:
                    fmt = str(getattr(a, "format", "") or "")
                    if pref in fmt:
                        return a
            return artifacts[0]

        try:
            jobs = await self.jobs_service.list_jobs()
            # removed verbose debug print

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
            # removed verbose debug print

            # Group by indicator_id
            by_indicator: Dict[str, List[Any]] = {}
            for j in jobs:
                ind = getattr(j, "indicator_id", None) or "unknown"
                by_indicator.setdefault(ind, []).append(j)
            # removed verbose debug print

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
                # removed verbose debug print
                # Sort descending by finishedAt to get latest first
                lst_sorted = sorted(
                    lst,
                    key=lambda x: (
                        getattr(x, "finishedAt", None) or getattr(x, "createdAt", None)
                    ),
                    reverse=True,
                )
                take = lst_sorted[: max(1, int(limit_per_indicator))]
                # removed verbose debug print
                for j in take:
                    artifacts: List[OutputArtifact] = getattr(j, "outputs", []) or []
                    picked = _pick_artifact(artifacts)
                    if not picked or not getattr(picked, "path", None):
                        # removed verbose debug print
                        continue
                    path = str(picked.path)
                    ext = str(getattr(picked, "ext", "") or "").strip() or (
                        Path(path).suffix.lstrip(".") or "unknown"
                    )
                    type_name = str(
                        getattr(picked, "format", "") or ""
                    ).strip() or self._get_file_type(ext)
                    # removed verbose debug print
                    if not os.path.exists(path):
                        # removed verbose debug print
                        continue

                    # Use the path directly
                    path_obj = Path(path)

                    # Get file metadata and stats
                    metadata = await self.get_result_metadata(path)
                    try:
                        file_stat = path_obj.stat()
                        size_bytes = file_stat.st_size
                        modified_at = datetime.fromtimestamp(
                            file_stat.st_mtime, tz=timezone.utc
                        )
                    except (OSError, IOError):
                        size_bytes = metadata.get("file_size", 0) or None
                        modified_at = None

                    result = ResultItem(
                        job_id=getattr(j, "id", "unknown"),
                        indicator_id=ind,
                        path=path,
                        ext=ext,
                        type=type_name,
                        layer_type=self._layer_type_from_kind(picked.kind),
                        metadata=metadata,
                        sizeBytes=size_bytes,
                        modifiedAt=modified_at,
                    )
                    # removed verbose debug print
                    results.append(result)

            # removed verbose debug print
            return results
        except Exception:
            return []

    async def get_job_results(self, job_id: str) -> List[ResultItem]:
        """Get results for a specific job.

        Raises typed exceptions with diagnostics so the route can map
        to precise HTTP errors instead of masking as 404.
        """
        diagnostics: Dict[str, Any] = {
            "job_id": job_id,
            "job_row_exists": False,
            "outputs_count": 0,
            "expected_paths": [],
            "missing_paths": [],
            "project_root": str(get_projects_root()),
            "active_project": str(get_active_project() or ""),
        }

        # Basic UUID sanity check (avoid 500s on malformed ids)
        try:
            import uuid as _uuid

            _uuid.UUID(job_id)
        except Exception:
            raise InvalidJobId("Invalid job id format", diagnostics=diagnostics)

        try:
            job = await self.jobs_service.get_job(job_id)
            diagnostics["job_row_exists"] = True
        except ValueError as e:
            # jobs_service raises ValueError when not found
            logger.warning(f"Job {job_id} not found: {e}")
            raise JobNotFound(str(e), diagnostics=diagnostics)
        except RuntimeError as e:
            # Bubble up DB availability issues distinctly
            if "Database connection unavailable" in str(e):
                raise DatabaseUnavailable(str(e), diagnostics=diagnostics)
            raise

        results: List[ResultItem] = []

        # Extract outputs
        artifacts: List[OutputArtifact] = getattr(job, "outputs", []) or []
        diagnostics["outputs_count"] = len(artifacts)

        if getattr(job, "status", None) == "completed":
            if not artifacts:
                raise NoOutputs(
                    "Job completed but recorded no outputs",
                    diagnostics=diagnostics,
                )

            # Validate paths
            for a in artifacts:
                output_path = str(getattr(a, "path", "") or "")
                diagnostics["expected_paths"].append(output_path)

                if not os.path.exists(output_path):
                    diagnostics["missing_paths"].append(output_path)
                    logger.warning(
                        f"Job {job_id} output {getattr(a, 'format', 'output')}: file does not exist at {output_path}"
                    )
                    continue

                # Extract file extension
                file_ext = str(getattr(a, "ext", "") or "").strip() or (
                    Path(output_path).suffix.lstrip(".") or "unknown"
                )
                type_name = str(
                    getattr(a, "format", "") or ""
                ).strip() or self._get_file_type(file_ext)
                indicator_id = getattr(job, "indicator_id", "unknown")

                # Get file metadata and stats
                path_obj = Path(output_path)
                metadata = await self.get_result_metadata(output_path)
                try:
                    file_stat = path_obj.stat()
                    size_bytes = file_stat.st_size
                    modified_at = datetime.fromtimestamp(
                        file_stat.st_mtime, tz=timezone.utc
                    )
                except (OSError, IOError):
                    size_bytes = metadata.get("file_size", 0) or None
                    modified_at = None

                result_item = ResultItem(
                    job_id=getattr(job, "id", "unknown"),
                    indicator_id=indicator_id,
                    path=output_path,
                    ext=file_ext,
                    type=type_name,
                    layer_type=self._layer_type_from_kind(a.kind),
                    metadata=metadata,
                    sizeBytes=size_bytes,
                    modifiedAt=modified_at,
                )
                results.append(result_item)

            # If no files materialized but outputs exist, raise missing
            if not results and diagnostics["expected_paths"]:
                raise ResultFilesMissing(
                    "Recorded outputs but files are missing",
                    diagnostics=diagnostics,
                )

            return results

        # Non-completed statuses: surface clearly instead of empty list
        raise NoOutputs(
            f"Job status is '{getattr(job, 'status', 'unknown')}', results available only for completed jobs",
            diagnostics=diagnostics,
        )

    async def get_result_metadata(self, result_path: str) -> Dict[str, Any]:
        """Get metadata for a specific result."""
        metadata = {"file_size": 0}

        try:
            path = Path(result_path)
            if path.exists():
                stat = path.stat()
                metadata["file_size"] = stat.st_size

        except (OSError, IOError):
            pass

        return metadata

    async def delete_result(self, job_id: str) -> Dict[str, Any]:
        """Delete result files for a job and optionally clear outputs from job record.

        Args:
            job_id: The job ID whose results should be deleted

        Returns:
            Dict with 'deleted_files' (list of deleted file paths) and 'cleared_outputs' (bool)

        Raises:
            ValueError: If job not found
        """
        deleted_files = []
        cleared_outputs = False

        try:
            # Get the job to find output files
            job = await self.jobs_service.get_job(job_id)

            if not job:
                raise ValueError(f"Job {job_id} not found")

            # Delete files from filesystem
            artifacts: List[OutputArtifact] = getattr(job, "outputs", []) or []
            for a in artifacts:
                try:
                    output_path = str(getattr(a, "path", "") or "")
                    path_obj = Path(output_path)

                    # Verify path is within project (safety check)
                    if not self._is_result_under_projects_root(str(path_obj)):
                        logger.warning(
                            f"Skipping deletion of {output_path} - not under projects root"
                        )
                        continue

                    if path_obj.exists() and path_obj.is_file():
                        path_obj.unlink()
                        deleted_files.append(str(path_obj))
                        logger.info(f"Deleted result file: {output_path}")

                        # Try to remove parent directory if empty (job output dir)
                        try:
                            parent_dir = path_obj.parent
                            if parent_dir.exists() and parent_dir.is_dir():
                                # Check if directory is empty (except maybe log file)
                                remaining_files = [
                                    f
                                    for f in parent_dir.iterdir()
                                    if f.is_file() and not f.name.endswith(".log")
                                ]
                                if not remaining_files:
                                    # Directory only has log file, safe to remove it too
                                    log_files = list(parent_dir.glob("*.log"))
                                    for log_file in log_files:
                                        log_file.unlink()
                                    parent_dir.rmdir()
                                    logger.info(
                                        f"Removed empty job directory: {parent_dir}"
                                    )
                        except OSError:
                            # Directory not empty or permission error - that's ok
                            logger.debug(
                                f"Could not remove directory {path_obj.parent}: directory not empty"
                            )

                except OSError as e:
                    logger.warning(f"Failed to delete file {output_path}: {e}")

            # Clear outputs from job record
            if deleted_files:
                async with JobStore() as store:
                    updated_job = await store.get_job(job_id)
                    if updated_job:
                        updated_job.outputs = []
                        await store.update_job(updated_job)
                        cleared_outputs = True
                        logger.info(f"Cleared outputs from job {job_id} record")

            return {
                "deleted_files": deleted_files,
                "cleared_outputs": cleared_outputs,
                "job_id": job_id,
            }

        except ValueError:
            raise
        except Exception as e:
            logger.error(f"Error deleting results for job {job_id}: {e}", exc_info=True)
            raise RuntimeError(f"Failed to delete results: {str(e)}") from e
