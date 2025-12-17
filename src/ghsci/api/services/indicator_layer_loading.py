from __future__ import annotations

import time
from typing import Any, Dict, Optional

from ghsci.api.models import LayerSource
from ghsci.api.services.step_manager import StepManager, with_heartbeat
from ghsci.spatial.indicators.loaders import LayerLoaderFactory
from ghsci.spatial.indicators.registry import get_indicator_schema


async def load_indicator_layers_with_progress(
    *,
    indicator_id: str,
    layers: Dict[str, LayerSource],
    run_context: Optional[Dict[str, Any]] = None,
    stepper: StepManager,
    heartbeat_interval_seconds: int = 30,
) -> Dict[str, Any]:
    """Prepare lazy layer handles for one indicator with job progress reporting.

    This belongs in the API/services layer (not `ghsci.spatial...`) because it:
    - emits job steps via StepManager
    - wraps long-running work with heartbeats (in this stage we only build handles)

    Args:
        indicator_id: Indicator whose schema defines required inputs.
        layers: Mapping of input layer name -> LayerSource.
        stepper: StepManager for step/progress updates.
        heartbeat_interval_seconds: Heartbeat cadence.

    Returns:
        Dict of layer name -> LayerHandle.

    Raises:
        ValueError: If a required layer source is missing or load fails.
    """
    loader_factory = LayerLoaderFactory(run_context=run_context)
    schema = get_indicator_schema(indicator_id)
    inputs = schema.input_layers or {}

    loaded: Dict[str, Any] = {}

    for lname, spec in inputs.items():
        step_key = f"loading_layer_{indicator_id}_{lname}"
        await stepper.next_step(
            step_key, message=f"Preparing layer handle for {lname} ({indicator_id})"
        )

        source = layers.get(lname)
        if source is None:
            raise ValueError(
                f"Missing layer source for '{lname}' (indicator {indicator_id})"
            )

        # Best-effort human-readable logs in the per-job log stream.
        stepper.log(f"Preparing handle for {lname} from {source.source_type}")

        start = time.time()
        try:
            layer_obj = await with_heartbeat(
                f"Preparing handle {indicator_id}:{lname}",
                lambda: loader_factory.load_layer(spec, source),
                stepper,
                interval=heartbeat_interval_seconds,
            )
        except Exception as e:
            msg = f"Failed to load layer '{lname}' for indicator '{indicator_id}': {e}"
            stepper.log(msg, level="error")
            raise ValueError(msg) from e

        elapsed = time.time() - start
        loaded[lname] = layer_obj

        stepper.log(f"Prepared handle for {lname} in {elapsed:.1f}s")

    return loaded
