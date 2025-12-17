from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path


def create(
    log_path: Path,
    created_at: datetime,
) -> Path:
    """Create the per-job log file (file-only; no DB metadata).

    Args:
        log_path: Canonical log file path
        created_at: Timestamp when job was created

    Returns:
        Path to created log file
    """
    if not log_path.exists():
        with open(log_path, "w") as f:
            f.write(f"Job created at {created_at.isoformat()}\n")
    return log_path


def append(log_path: Path, message: str) -> None:
    try:
        with open(log_path, "a") as f:
            f.write(f"[{datetime.now(timezone.utc).isoformat()}] {message}\n")
    except Exception:
        # Do not fail job on log append errors
        pass


def read(log_path: Path) -> str:
    if not log_path or not Path(log_path).exists():
        return ""
    try:
        return Path(log_path).read_text()
    except Exception:
        return ""
