"""Street-network backend selection: per-project, or a box-wide force.

The percent-based canary machinery this module once carried finished its job
— ``columnar_v1`` shipped as the certified default — and was retired; the two
force modes remain as the documented emergency rollback.
"""

from __future__ import annotations

from typing import Literal

NetworkBackend = Literal["legacy_osmnx_xml", "columnar_v1"]
RolloutMode = Literal["configured", "legacy_osmnx_xml", "columnar_v1"]


def select_network_backend(
    *, configured: NetworkBackend, mode: RolloutMode
) -> NetworkBackend:
    """The project's configured backend, unless the deployment forces one."""
    return configured if mode == "configured" else mode
