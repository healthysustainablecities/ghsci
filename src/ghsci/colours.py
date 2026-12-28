"""The map colours, shared by the web app and the PDF report (ADR 0031).

``colours.json`` holds every colour scale, says which topic, metric and layer of data
uses which, and into how many classes a map is divided. The web build inlines the
same file (``svelte/src/lib/colours``).

Not imported by ``ghsci.indicators`` or ``ghsci.spatial``: their code identifies
stored results, and a shade must never make a city recompute.
"""

from __future__ import annotations

import json
import math
from functools import cache
from importlib import resources
from typing import Any


@cache
def _file() -> dict[str, Any]:
    text = resources.files(__package__).joinpath("colours.json").read_text("utf-8")
    loaded: dict[str, Any] = json.loads(text)
    return loaded


#: The study area's outline and fill.
STUDY_AREA: str = _file()["study_area"]

#: The classes of a map of shares, or of one classed by the city's own values.
#: After changing it, bump ``version`` in ``report_settings_identity``
#: (``reports/build.py``), or existing PDFs still count as current.
CLASSES: int = _file()["classes"]


def percent_breaks() -> tuple[float, ...]:
    """Where the classes of a share, 0 to 100 %, meet."""
    return tuple(100 / CLASSES * k for k in range(1, CLASSES))


def sample(scale: str, n: int) -> list[str]:
    """``n`` colours evenly along ``scale``, lowest first; one is its highest."""
    stops = [
        tuple(int(colour[i : i + 2], 16) for i in (1, 3, 5))
        for colour in _file()["scales"][scale]
    ]
    colours = []
    for step in range(n):
        at = (step / (n - 1) if n > 1 else 1) * (len(stops) - 1)
        low = min(int(at), len(stops) - 2)
        colours.append(
            "#"
            + "".join(
                f"{math.floor(a + (b - a) * (at - low) + 0.5):02x}"
                for a, b in zip(stops[low], stops[low + 1], strict=True)
            )
        )
    return colours


def scale_of_metric(key: str, topic: str) -> str:
    """The scale of a published metric: its own, or its topic's."""
    own = _file()["metrics"].get(key)
    scale: str = own["scale"] if own else _file()["topics"][topic]
    return scale


def scale_of_layer(layer_id: str) -> str:
    """The scale of a raster layer of data."""
    scale: str = _file()["layers"][layer_id]
    return scale


__all__ = [
    "CLASSES",
    "STUDY_AREA",
    "percent_breaks",
    "sample",
    "scale_of_layer",
    "scale_of_metric",
]
