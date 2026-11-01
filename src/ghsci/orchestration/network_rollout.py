"""Street-network backend selection: per-project, or a box-wide force.

The percent-based canary machinery this module once carried finished its job
— ``columnar_v1`` shipped as the certified default — and was retired; the two
force modes remain as the documented emergency rollback.

The legacy fold has a lever of its own, ``LegacyFoldEngine``: a box-wide force of
``legacy_osmnx_xml`` would also send every other project's network back to the
slow builder.
"""

from __future__ import annotations

from typing import Literal

NetworkBackend = Literal["legacy_osmnx_xml", "columnar_v1"]
RolloutMode = Literal["configured", "legacy_osmnx_xml", "columnar_v1"]
#: ``auto`` builds the legacy fold on arrays and hands OSMnx what the arrays cannot
#: promise an equal result for; ``oracle`` builds every fold with OSMnx.
LegacyFoldEngine = Literal["auto", "oracle"]


def select_network_backend(
    *, configured: NetworkBackend, mode: RolloutMode
) -> NetworkBackend:
    """The project's configured backend, unless the deployment forces one."""
    return configured if mode == "configured" else mode
