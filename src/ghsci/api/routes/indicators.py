"""Indicators API endpoints."""

import logging
import uuid
from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, HTTPException, status

from ghsci.api.exceptions import APIException, IndicatorNotFoundError, JobEnqueueError
from ghsci.api.models import (
    IndicatorSchema,
    LayerSourceType,
    RunIndicatorRequest,
    RunIndicatorResponse,
)

# Import modules instead of symbols so tests can patch e.g. ghsci.api.services.jobs_store.JobStore
from ghsci.api.services import jobs_store as jobs_store_module
from ghsci.api.services.indicator_job_orchestrator import IndicatorJobOrchestrator
from ghsci.api.services.indicators_service import IndicatorsService
from ghsci.api.services.jobs_service import JobsService
from ghsci.api.services.parameter_validator import ParameterValidator
from ghsci.api.utils.serialization import stable_json_sha256

logger = logging.getLogger(__name__)

router = APIRouter()

# Legacy deterministic job id generation is no longer used at route level


@router.get(
    "/indicators",
    response_model=List[IndicatorSchema],
    response_model_exclude_none=True,
    tags=["indicators"],
    summary="List all available indicators",
)
async def list_indicators() -> List[IndicatorSchema]:
    """List all available indicators.

    Returns complete indicator schemas with all fields (input_layers, parameters,
    output_type, output_format). Uses the same schema format as
    /indicators/{indicator_id}/schema, just for all indicators.
    """
    logger.debug("Listing all available indicators")
    indicators_service = IndicatorsService()
    return await indicators_service.list_indicators()


@router.get(
    "/indicators/{indicator_id}/schema",
    response_model=IndicatorSchema,
    response_model_exclude_none=True,
    tags=["indicators"],
    summary="Get full indicator schema",
)
async def get_indicator_schema_endpoint(
    indicator_id: str, include_dependencies: bool = False
) -> IndicatorSchema:
    """Get full indicator schema including all detailed fields.

    Returns complete metadata: input_layers, parameters, output_type, output_format.
    """
    logger.debug(f"Fetching schema for indicator: {indicator_id}")
    try:
        indicators_service = IndicatorsService()
        return await indicators_service.get_indicator_schema(
            indicator_id, include_dependencies=include_dependencies
        )
    except ValueError:
        raise IndicatorNotFoundError(indicator_id)
    except Exception as e:
        logger.error(f"Failed to get indicator schema: {e}", exc_info=True)
        raise HTTPException(
            status_code=500, detail="Internal error retrieving indicator schema"
        )


def _validate_layer_source(
    layer_name: str, layer_source, source_type: LayerSourceType
) -> None:
    """Validate layer source based on its type.

    Args:
        layer_name: Name of the layer for error messages.
        layer_source: The LayerSource object to validate.
        source_type: The type of source (file, database, service).

    Raises:
        HTTPException: If validation fails.
    """
    if source_type == LayerSourceType.FILE:
        if not layer_source.path:
            raise HTTPException(
                status_code=400,
                detail=f"Layer '{layer_name}' (file source) requires 'path' field",
            )
    elif source_type == LayerSourceType.DATABASE:
        if not layer_source.connection:
            raise HTTPException(
                status_code=400,
                detail=f"Layer '{layer_name}' (database source) requires 'connection' field",
            )
    elif source_type == LayerSourceType.SERVICE:
        if not layer_source.service_url:
            raise HTTPException(
                status_code=400,
                detail=f"Layer '{layer_name}' (service source) requires 'service_url' field",
            )


@router.post(
    "/indicators/{indicator_id}/run",
    response_model=RunIndicatorResponse,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["indicators"],
    summary="Run an indicator with specified parameters",
    description="""
    Execute an indicator computation with custom parameters and layers.

    **Async Operation**: Returns 202 Accepted immediately, job executes in background.

    **Deduplication**:
    - `allow_duplicate=False` (default): Returns existing job if identical parameters were used
    - `allow_duplicate=True`: Forces new computation even if parameters match

    **Request Validation**:
    - All required input layers must be provided
    - Parameters must match the indicator's schema
    - Layer sources must include required fields (path for files, connection for databases, etc.)
    """,
)
async def run_indicator(
    indicator_id: str,
    request: RunIndicatorRequest,
) -> RunIndicatorResponse:
    """Run an indicator with explicit deduplication control.

    The `allow_duplicate` parameter lets clients balance:
    - Efficiency (reuse results) via allow_duplicate=False
    - Freshness (recompute) via allow_duplicate=True for volatile data

    Args:
        indicator_id: The ID of the indicator to run.
        request: The request containing parameters and layers.

    Returns:
        RunIndicatorResponse with job ID and status.

    Raises:
        HTTPException: 400 for validation errors, 500 for internal errors.
    """
    logger.debug(
        f"Indicator run request: {indicator_id}, allow_duplicate={request.allow_duplicate}"
    )

    # Validate indicator exists and get schema
    try:
        indicators_service = IndicatorsService()
        schema = await indicators_service.get_indicator_schema(indicator_id)
    except ValueError:
        raise IndicatorNotFoundError(indicator_id)
    except Exception as e:
        logger.error(f"Failed to retrieve indicator schema: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Failed to retrieve indicator schema",
        )

    # Validate parameters against schema
    try:
        if schema.parameters:
            validated_parameters = ParameterValidator.validate_and_fill(
                request.parameters,
                schema.parameters,
            )
        else:
            validated_parameters = request.parameters
        request.parameters = validated_parameters
    except APIException:
        raise
    except Exception as e:
        logger.warning(f"Parameter validation failed: {e}")
        raise HTTPException(
            status_code=400, detail=f"Parameter validation failed: {str(e)}"
        )

    # Validate layers against schema
    try:
        if schema.input_layers:
            # Check for unknown layers
            for lname in request.layers:
                if lname not in schema.input_layers:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Unknown layer '{lname}' - expected one of: {', '.join(schema.input_layers.keys())}",
                    )

            # Validate each layer source has required fields
            for lname, layer_source in request.layers.items():
                _validate_layer_source(lname, layer_source, layer_source.source_type)

            # Check that all required layers are provided
            for lname in schema.input_layers:
                if lname not in request.layers:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Missing required layer source: '{lname}'",
                    )
        elif request.layers:
            # Schema defines no input layers but request provides some
            raise HTTPException(
                status_code=400,
                detail=f"Indicator '{indicator_id}' accepts no input layers",
            )
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"Layer validation failed: {e}")
        raise HTTPException(
            status_code=400, detail=f"Layer validation failed: {str(e)}"
        )

    # Validate active project exists
    try:
        from ghsci.settings.loader import get_active_project

        project_id = get_active_project()
        if not project_id:
            raise HTTPException(
                status_code=400,
                detail="No active project. Select or create a project before running indicators.",
            )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get active project: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Internal error retrieving project")

    # Load config.yaml once at submission time and snapshot full UserConfig for the run.
    # Execution must not read config.yaml or depend on global active-project settings.
    try:
        from ghsci.settings import reload_settings
        from ghsci.settings.loader import get_active_project_name

        state = reload_settings()
        user_config = state.user.model_dump(mode="json")
        # Merge sample_points from request if provided (overrides config.yaml)
        if request.sample_points is not None:
            user_config["sample_points"] = request.sample_points
        region_name = ((user_config.get("region") or {}).get("name") or "").strip()
        if not region_name:
            raise HTTPException(
                status_code=400,
                detail="Invalid project configuration: region.name is required.",
            )
        project_name = get_active_project_name()
        if not project_name:
            raise HTTPException(
                status_code=500,
                detail="Active project name could not be resolved.",
            )
        config_hash = stable_json_sha256(user_config)
        config_loaded_at = datetime.now(timezone.utc).isoformat()
        run_context = {
            "project_id": project_id,
            "project_name": project_name,
            "user_config": user_config,
            "config_hash": config_hash,
            "config_loaded_at": config_loaded_at,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to load/snapshot project config: {e}", exc_info=True)
        raise HTTPException(
            status_code=500, detail="Failed to load project configuration"
        )

    # Create run + per-indicator jobs (no enqueue here; scheduler owns enqueue)
    try:
        orchestrator = IndicatorJobOrchestrator()
        submitted = await orchestrator.submit_run(
            indicator_id=indicator_id,
            request=request,
            project_id=project_id,
            run_context=run_context,
            allow_duplicate=bool(request.allow_duplicate),
        )
        logger.info(
            f"Run submitted successfully: run_id={submitted.run_id} target_job_id={submitted.target_job_id} indicator={indicator_id}"
        )
    except JobEnqueueError:
        # JobEnqueueError already has proper status/message
        raise
    except ValueError as e:
        logger.warning(f"Run submission validation error: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to submit run: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to submit run")

    # Return response with actual job status (reused or newly created)
    actual_status = "queued"

    response = RunIndicatorResponse(
        run_id=submitted.run_id,
        target_job_id=submitted.target_job_id,
        jobs=submitted.jobs,
        indicator_id=indicator_id,
        status=actual_status,
        message="Job submitted",
    )
    logger.debug(f"Returning job response: {response.model_dump()}")
    return response
