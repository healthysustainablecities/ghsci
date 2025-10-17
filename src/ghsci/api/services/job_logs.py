from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ghsci.settings.loader import get_project_output_dir
from ghsci.utils.paths import compute_job_log_path


def create(job_id: str, indicator_id: str, region: str, created_at: datetime) -> Path:
    """Create the per-job log file (file-only; no DB metadata)."""
    log_path = compute_job_log_path(region, indicator_id, job_id)
    if not log_path.exists():
        with open(log_path, "w") as f:
            f.write(f"Job {job_id} created at {created_at.isoformat()}\n")
    return log_path


def path(job_id: str) -> Optional[Path]:
    """Locate job log file by scanning the project output directory.

    Deterministic filename: job_{job_id}.log under any indicator job dir.
    """
    try:
        root = get_project_output_dir()
        target = f"job_{job_id}.log"
        # Walk a shallow tree; job dirs are within output/*/indicators/*/job_<id>/
        for p in root.rglob(target):
            if p.is_file():
                return p
        return None
    except Exception:
        return None


def append(job_id: str, message: str) -> None:
    p = path(job_id)
    if not p:
        return
    try:
        with open(p, "a") as f:
            f.write(f"[{datetime.now(timezone.utc).isoformat()}] {message}\n")
    except Exception:
        # Do not fail job on log append errors
        pass


def read(job_id: str) -> str:
    p = path(job_id)
    if not p or not p.exists():
        return ""
    try:
        return p.read_text()
    except Exception:
        return ""
