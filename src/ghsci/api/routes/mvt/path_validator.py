"""Path validation for MVT endpoints.

Replaces S3 URL handling from fast-geoparquet-features with secure
local filesystem path validation using ghsci.settings allowlists.
"""

from pathlib import Path
from typing import Optional

from fastapi import HTTPException

import ghsci.settings as settings_mod
from ghsci.settings.loader import get_active_project, get_projects_root


def validate_and_resolve_path(path: str) -> Path:
    """Validate and resolve a user-provided path for MVT endpoints.

    This replaces S3 URL handling with secure local filesystem validation.
    Uses the same allowlist approach as the rest of the GHSci application.

    Args:
        path: User-provided path (can be absolute or project-relative)

    Returns:
        Resolved Path object pointing to validated local file

    Raises:
        HTTPException: If path is invalid, not allowed, or doesn't exist
    """
    # Reject URL-like inputs and dangerous patterns
    if path.startswith(("http://", "https://", "file://")) or ".." in path:
        raise HTTPException(
            status_code=400, detail="Only local filesystem paths are supported"
        )

    # Build allowlist of permitted directories
    allowlist = [
        settings_mod.get_settings().core.data_dir.resolve(),
        settings_mod.get_settings().core.working_dir.resolve(),
    ]

    # Add project-specific directories
    try:
        from ghsci.settings.loader import get_output_dir

        project_output_dir = get_output_dir()
        allowlist.append(project_output_dir.resolve())

        # Add projects root for broader access
        try:
            projects_root = get_projects_root()
            allowlist.append(projects_root.resolve())
        except Exception:
            pass

        # Add active project subdirectories
        active_project = get_active_project()
        if active_project:
            try:
                from ghsci.settings.loader import get_active_project_name

                project_name = get_active_project_name()
                if project_name:
                    project_root = (projects_root / project_name).resolve()
                    allowlist.extend(
                        [
                            project_root,
                            (project_root / "data").resolve(),
                            (project_root / "output").resolve(),
                            (project_root / "working").resolve(),
                        ]
                    )
            except Exception:
                pass
    except RuntimeError:
        # No active project - only use core directories
        pass

    # Convert to Path and attempt resolution
    candidate = Path(path)

    resolved: Optional[Path] = None
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        # Try resolving relative to each allowed base directory
        for base in allowlist:
            trial = (base / candidate).resolve()
            if trial.exists():
                resolved = trial
                break

    if resolved is None or not resolved.exists():
        raise HTTPException(status_code=404, detail=f"File not found: {path}")

    # Security check: ensure resolved path is within allowed directories
    is_allowed = False
    for base in allowlist:
        try:
            if resolved.is_relative_to(base):
                is_allowed = True
                break
        except ValueError:
            # is_relative_to can raise ValueError for some edge cases
            continue

    if not is_allowed:
        raise HTTPException(
            status_code=403, detail="Access to this path is not allowed"
        )

    return resolved
