"""Per-account disk footprint, cached (21_MULTI_USER.md §6.1).

Measuring is a filesystem walk — ``rglob`` plus a ``stat`` per file — so it can
take minutes on a real deployment and cannot happen on a GET. The console reads
this table; a background sweep writes it.

**Nothing here is a quota.** There is no limit, no ceiling and no refusal path.
"""

from __future__ import annotations

from datetime import datetime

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
