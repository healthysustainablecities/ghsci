"""Read the settings this server has stored: drafts, snapshots and queued jobs."""

from __future__ import annotations

import json

from ghsci.settings.project_config import ProjectConfig


def stored_project_config(stored: object) -> ProjectConfig:
    """``ProjectConfig`` from stored settings, as JSON text or already parsed.

    A key this version does not know is skipped, so removing a setting leaves every
    stored project readable; a value that is no longer valid is still an error.
    Settings from outside (a file, a request) never come here: they stay strict,
    so a misspelt key is refused."""
    raw = json.loads(stored) if isinstance(stored, str) else stored
    return ProjectConfig.model_validate(raw, extra="ignore")
