"""A user's own copy of a built-in example, as ``POST /templates/.../instantiate``
leaves it: an owned project under the fixture's own codename."""

from __future__ import annotations

from uuid import uuid4

from ghsci.settings.examples import las_palmas_template
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import ProjectRecord
from ghsci.storage.sqlite.backend import SqliteControlPlane


def own_example_copy(plane: SqliteControlPlane, owner_id: str) -> ProjectRecord:
    config = las_palmas_template()
    return plane.project_config.save_draft(
        ProjectId(uuid4()),
        name=config.name,
        codename=config.codename,
        config=config.model_dump(mode="json", by_alias=True),
        create_if_absent=True,
        owner_id=owner_id,
    )
