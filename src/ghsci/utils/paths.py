from __future__ import annotations

from pathlib import Path


def sanitize_directory_name(name: str) -> str:
    import re

    sanitized = (name or "default").lower()
    sanitized = re.sub(r"[\s,]+", "_", sanitized)
    sanitized = re.sub(r"[^\w\-_.]", "", sanitized)
    sanitized = re.sub(r"_+", "_", sanitized)
    sanitized = sanitized.strip("_")
    return sanitized or "default"


def _get_output_dir() -> Path:
    from ghsci.settings.loader import get_project_output_dir

    return get_project_output_dir()


def compute_job_output_dir(
    region_or_location_name: str, indicator_id: str, job_id: str
) -> Path:
    base_name = sanitize_directory_name(region_or_location_name)
    output_dir: Path = _get_output_dir()
    job_dir = output_dir / base_name / "indicators" / indicator_id / f"job_{job_id}"
    job_dir.mkdir(parents=True, exist_ok=True)
    return job_dir


def compute_job_log_path(
    region_or_location_name: str, indicator_id: str, job_id: str
) -> Path:
    job_dir = compute_job_output_dir(region_or_location_name, indicator_id, job_id)
    return job_dir / f"job_{job_id}.log"
