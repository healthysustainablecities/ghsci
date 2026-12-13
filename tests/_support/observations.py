"""Write observations and read the rows back, for tests that assert on them."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ghsci.storage.interfaces.observation import ObservationRow, ObservationWrite


def written_rows(repo: Any, writes: Iterable[ObservationWrite]) -> list[ObservationRow]:
    """``writes`` saved through ``repo``, read back in write order."""
    return list(repo.list_observations_by_ids(repo.write_current_observations(writes)))
