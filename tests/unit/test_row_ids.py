"""Row ids are UUIDv7, and repositories are not allowed to mint their own.

The baseline DDL claimed "UUIDv7 chosen client-side" from the beginning; the code
called ``uuid4()`` in 55 places. These tests exist so the claim and the code cannot
drift apart again — one asserts the property, the other asserts that the only
places allowed to produce a stored id go through the audit point.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from ghsci.storage.ids import new_row_id
from ghsci.storage.sqlite.repositories.workflow import new_id

_SRC = Path(__file__).resolve().parents[2] / "src/ghsci"


def test_a_new_row_id_is_a_uuidv7() -> None:
    value = new_row_id()

    assert value.version == 7
    assert value.variant == "specified in RFC 4122"


def test_row_ids_sort_in_creation_order() -> None:
    """The whole point of v7 over v4, and the property every claimed benefit
    rests on: a B-tree insert lands at the right-hand edge rather than at a
    random leaf. Two batches a few milliseconds apart, because within a single
    millisecond ordering comes from the counter rather than the timestamp — both
    have to hold or the ordering is not usable."""
    first = [new_row_id() for _ in range(20)]
    # Mint until the clock's millisecond actually advances, instead of a fixed
    # sleep hoping it did: deterministic under any scheduler, and the test
    # still proves cross-millisecond ordering (a UUIDv7's leading 48 bits are
    # the millisecond timestamp).

    def _ms(value: Any) -> int:
        return int.from_bytes(value.bytes[:6], "big")

    deadline = time.monotonic() + 2.0
    probe = new_row_id()
    while _ms(probe) == _ms(first[-1]):
        assert time.monotonic() < deadline, "clock stuck within one millisecond"
        probe = new_row_id()
    second = [probe] + [new_row_id() for _ in range(19)]

    assert first == sorted(first), "ids minted inside one millisecond are unordered"
    assert first + second == sorted(first + second)


def test_the_sqlite_control_plane_shares_the_audit_point() -> None:
    """`repositories.workflow.new_id` predates `new_row_id` and had its own
    `uuid4()`. It delegates now, so the control plane cannot quietly keep minting
    v4 while everything else moved."""
    from uuid import UUID

    assert UUID(new_id()).version == 7


def test_no_repository_mints_its_own_id() -> None:
    """Every id a repository writes is a stored id, so `uuid4()` inside one is
    either a v4 primary key or a value that should have been content-derived.
    Neither is wanted, and the sweep that introduced `new_row_id` would otherwise
    be undone by the next repository written from an older neighbour.

    Deliberately NOT a project-wide ban: lock-owner tokens, request ids, tombstone
    markers and temporary filenames still want full randomness, and a v7 there
    would leak an acquisition time for nothing. A repository that genuinely needs
    one says so on the line above with `uuid4 deliberate:` and a reason — the
    exemption lives at the call site, where the next reader is, rather than in a
    list here that they would never see.
    """
    offenders = []
    for sub in ("storage/duckdb", "storage/sqlite/repositories"):
        for path in sorted((_SRC / sub).rglob("*.py")):
            lines = path.read_text().splitlines()
            for i, line in enumerate(lines, start=1):
                if not re.search(r"\buuid4\(", line):
                    continue
                window = " ".join(lines[max(0, i - 4) : i])
                if "uuid4 deliberate:" in window:
                    continue
                offenders.append(f"{path.relative_to(_SRC)}:{i}")

    assert offenders == [], f"repositories minting raw uuid4: {offenders}"
