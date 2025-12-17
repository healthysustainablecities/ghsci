"""Job-related utility functions.

This module contains shared utilities for job processing, including parameter
hashing for deduplication and other job-related operations.
"""

import hashlib
import json
from typing import Any, Dict, Optional

from ghsci.api.models import LayerSource


def compute_job_param_hash(
    indicator_id: str,
    parameters: Dict[str, Any],
    layers: Dict[str, LayerSource],
    context: Optional[Dict[str, Any]] = None,
) -> str:
    """Compute deterministic SHA256 hash for job parameter deduplication.

    This function creates a consistent hash from indicator parameters and layer
    sources, enabling deduplication when allow_duplicate=False. The hash is
    deterministic: identical inputs always produce identical hashes.

    Args:
        indicator_id: The indicator identifier (e.g., "population_per_sqkm").
        parameters: Dictionary of parameter values for the indicator.
        layers: Dictionary mapping layer names to LayerSource objects.
        context: Optional deterministic context (e.g., region snapshot) that
            should participate in deduplication.

    Returns:
        Hexadecimal SHA256 hash string (64 characters).

    Notes:
        - Uses exclude_none=True for consistent hashing of optional fields.
        - Deterministic: identical inputs always produce identical hashes.
        - Used for deduplication when allow_duplicate=False.
        - Handles both LayerSource objects and plain dictionaries.

    Example:
        >>> hash1 = compute_job_param_hash(
        ...     "pop_indicator",
        ...     {"year": 2020},
        ...     {"pop": LayerSource(source_type="file", path="/data/pop.tif")}
        ... )
        >>> hash2 = compute_job_param_hash(
        ...     "pop_indicator",
        ...     {"year": 2020},
        ...     {"pop": LayerSource(source_type="file", path="/data/pop.tif")}
        ... )
        >>> hash1 == hash2  # True - identical inputs produce identical hashes
        True
    """
    # Normalize layers to dictionaries, excluding None values for consistency
    layers_dict: Dict[str, Any] = {}
    for layer_name, layer_source in layers.items():
        if hasattr(layer_source, "model_dump"):
            # LayerSource Pydantic model - use exclude_none=True for consistency
            layers_dict[layer_name] = layer_source.model_dump(exclude_none=True)
        else:
            # Plain dictionary - use as-is
            layers_dict[layer_name] = layer_source

    # Combine all components into a single dictionary
    combined = {
        "indicator_id": indicator_id,
        "parameters": parameters or {},
        "layers": layers_dict,
    }

    if context:
        combined["context"] = context

    # Create deterministic JSON serialization
    # sort_keys=True ensures consistent ordering regardless of insertion order
    # No default=str to ensure non-serializable objects fail early
    payload = json.dumps(combined, sort_keys=True)

    # Compute SHA256 hash and return as hexadecimal string
    return hashlib.sha256(payload.encode()).hexdigest()
