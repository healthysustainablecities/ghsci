from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict


def sanitize_directory_name(name: str) -> str:
    import re

    sanitized = (name or "default").lower()
    sanitized = re.sub(r"[\s,]+", "_", sanitized)
    sanitized = re.sub(r"[^\w\-_.]", "", sanitized)
    sanitized = re.sub(r"_+", "_", sanitized)
    sanitized = sanitized.strip("_")
    return sanitized or "default"


def project_relative(path: Path) -> str:
    """Return a path relative to the projects root when possible.

    Falls back to the original string on failure.
    """
    try:
        from ghsci.settings.loader import get_projects_root

        root = Path(get_projects_root()).resolve()
        return str(Path(path).resolve().relative_to(root))
    except Exception:
        return str(path)


def get_output_dir() -> Path:
    """Compatibility wrapper for output directory resolution.

    Source of truth lives in `ghsci.settings.loader.get_output_dir`.
    Some tests and legacy callers still import this symbol from `ghsci.utils.paths`.
    """
    from ghsci.settings.loader import get_output_dir as _get_output_dir

    return Path(_get_output_dir())


@dataclass(frozen=True)
class JobPaths:
    job_dir: Path
    log_path: Path


def compute_job_paths(
    *,
    run_context: Dict[str, Any],
    indicator_id: str,
    job_id: str,
) -> JobPaths:
    """Compute canonical paths for a job (single source of truth).

    Canonical structure:
      <projects_root>/<project_name>/output/<region>/indicators/<indicator_id>/job_<job_id>/
      log file at: <job_dir>/job_<job_id>.log

    Execution must not depend on global active-project state or read config.yaml.
    Required values are sourced from runs.context (run_context).
    """
    if not indicator_id or not str(indicator_id).strip():
        raise ValueError("indicator_id is required")
    if not job_id or not str(job_id).strip():
        raise ValueError("job_id is required")
    indicator_id = str(indicator_id).strip()
    job_id = str(job_id).strip()

    if not isinstance(run_context, dict):
        raise ValueError("run_context must be a dict")

    project_name = str(run_context.get("project_name") or "").strip()
    if not project_name:
        raise ValueError("run_context.project_name is required")

    user_cfg = run_context.get("user_config")
    if not isinstance(user_cfg, dict):
        raise ValueError("run_context.user_config is required")
    region = user_cfg.get("region")
    if not isinstance(region, dict):
        raise ValueError("run_context.user_config.region is required")
    region_name = str(region.get("name") or "").strip()
    if not region_name:
        raise ValueError("run_context.user_config.region.name is required")

    from ghsci.settings.loader import get_projects_root

    project_output_root = Path(get_projects_root()) / project_name / "output"
    base_name = sanitize_directory_name(region_name)
    job_dir = (
        project_output_root / base_name / "indicators" / indicator_id / f"job_{job_id}"
    )
    job_dir.mkdir(parents=True, exist_ok=True)
    log_path = job_dir / f"job_{job_id}.log"
    return JobPaths(job_dir=job_dir, log_path=log_path)
