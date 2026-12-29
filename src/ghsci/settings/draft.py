"""Read the settings this server has stored: drafts, snapshots and queued jobs."""

from __future__ import annotations

import json

from ghsci.settings.project_config import ProjectConfig


def stored_project_config(stored: object) -> ProjectConfig:
    """``ProjectConfig`` from stored settings, as JSON text or already parsed.

    A key this version does not know is skipped, so removing a setting leaves every
    stored project readable; a value that is no longer valid is still an error.
    A draft is stored as it is sent, so a misspelt key is skipped here too: the
    project file's page names every key no setting has, and ``/config/validate``
    refuses it."""
    raw = json.loads(stored) if isinstance(stored, str) else stored
    return ProjectConfig.model_validate(raw, extra="ignore")
