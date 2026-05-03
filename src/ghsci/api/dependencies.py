"""FastAPI dependency wiring for backend handles."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from ghsci.storage.interfaces.project_config import ProjectConfigRepository


def get_project_config_repo(request: Request) -> ProjectConfigRepository:
    """Pull the ``ProjectConfigRepository`` off ``app.state.backend``."""
    return request.app.state.backend.project_config  # type: ignore[no-any-return]


ProjectConfigRepoDep = Annotated[
    ProjectConfigRepository, Depends(get_project_config_repo)
]
