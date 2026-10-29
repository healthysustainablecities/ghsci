"""Small, shared resource policy for temporary analytical sessions."""

from typing import Any


def configure_scan_session(
    con: Any,
    *,
    memory_limit_mib: int,
    spill_dir: str,
    threads: int | None = None,
    scratch_limit_bytes: int = 0,
) -> None:
    """Bound engine buffers and fan-out; this is not a process RSS ceiling."""
    con.execute("SET memory_limit = ?", [f"{memory_limit_mib} MiB"])
    # Hash-join partitions need a minimum working set per worker. The OSM
    # reader established this floor; sharing it avoids unbounded fan-out here.
    capacity = max(1, memory_limit_mib // 64)
    con.execute(
        "SET threads = ?",
        [min(max(1, threads), capacity) if threads is not None else capacity],
    )
    con.execute("SET temp_directory = ?", [spill_dir])
    if scratch_limit_bytes:
        con.execute("SET max_temp_directory_size = ?", [f"{scratch_limit_bytes} B"])
    con.execute("SET TimeZone = 'UTC'")
