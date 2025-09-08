from __future__ import annotations

from typing import Any

from .core import Layer
from .metadata import attach_layer_metadata


def embed_metadata(layer: Layer, policy: str = "standard") -> Any:
    """Attach metadata to the native payload for interop.

    - policy="standard": attach only standard keys (as implemented in attach_layer_metadata)
    - policy="full": attach the full layer.metadata
    - policy="none": no-op
    Returns the native payload (may be the same object or a copy depending on backend).
    """
    if policy == "none":
        return layer.data

    payload = layer.data
    metadata = (
        layer.metadata
        if policy == "full"
        else {
            k: v
            for k, v in layer.metadata.items()
            if k
            in set(
                [
                    "source",
                    "dataset_version",
                    "year",
                    "resolution",
                    "source_url",
                    "license",
                    "parameters",
                    "crs",
                    "created_at",
                ]
            )
        }
    )

    return attach_layer_metadata(payload, metadata)


def serialize_metadata(layer: Layer) -> dict:
    """Return a JSON-safe copy of the layer metadata suitable for persistence."""
    # For now metadata is assumed JSON-serializable; deep copy could be added if needed
    return dict(layer.metadata)


__all__ = ["embed_metadata", "serialize_metadata"]
