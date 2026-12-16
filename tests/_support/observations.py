"""Write observations and read the rows back, for tests that assert on them."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ghsci.storage.interfaces.observation import ObservationRow, ObservationWrite


def written_rows(
    repo: Any, writes: Iterable[ObservationWrite], *, type_slug: str = "grid_cell"
) -> list[ObservationRow]:
    """``writes`` on places of ``type_slug`` saved through ``repo``, read back in
    write order."""
    ids = repo.write_current_observations(writes)
    rows = {
        str(row.id): row
        for row in repo.list_current_observations(feature_type_slug=type_slug)
    }
    return [rows[i] for i in ids]
