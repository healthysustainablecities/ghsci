"""Per-account disk footprint, cached (21_MULTI_USER.md §6.1).

Measuring is a filesystem walk — ``rglob`` plus a ``stat`` per file — so it can
take minutes on a real deployment and cannot happen on a GET. The console reads
this table; a background sweep writes it.

**Nothing here is a quota.** There is no limit, no ceiling and no refusal path.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field


class UserStorageUsage(BaseModel):
    """One account's measured footprint, split by where the bytes live so an
    administrator can tell "uploaded a huge file once" from "runs a lot of
    analyses"."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: str
    #: Non-negative at the boundary as well as in the schema. A negative
    #: footprint means the measurement is broken, and storing it would carry
    #: that breakage into a number an administrator trusts.
    total_bytes: int = Field(ge=0)
    uploads_bytes: int = Field(ge=0)
    project_data_bytes: int = Field(ge=0)
    artifacts_bytes: int = Field(ge=0)
    #: When the walk ran. The console never renders a byte count without it.
    measured_at: datetime


class UserStorageUsageRepository(Protocol):
    """The cache the administration console reads and the sweep writes."""

    def list_all(self) -> dict[str, UserStorageUsage]:
        """Every measured account, keyed by user id.

        Whole-table: the console merges this against the user list in memory,
        the same way it merges project counts.
        """
        ...

    def replace_all(self, rows: list[UserStorageUsage]) -> None:
        """Swap the entire table, atomically.

        Replace rather than upsert so rows for deleted accounts self-heal —
        nothing else in the system has to remember this cache exists, and
        account deletion needs no hook into it.

        Atomic because a half-written table would be indistinguishable from a
        real measurement: every figure carries a timestamp, and a partial sweep
        would stamp fresh times on stale numbers.
        """
        ...

    def purge_all(self) -> None:
        """Forget every measurement.

        Called by the ONLINE factory reset, which keeps the control plane as a
        file and purges its tables by hand. Without it the console would report
        a confident footprint for data that was deleted seconds earlier.
        """
        ...
