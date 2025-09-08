"""Indicators service for managing indicator metadata and execution."""

from typing import Any, Dict, List, Optional

from ghsci.api.models import IndicatorBasic, IndicatorSchema, RunIndicatorRequest
from ghsci.api.services.jobs_service import JobsService
from ghsci.settings import settings
from ghsci.spatial.indicators.registry import _INDICATORS, get_indicator_schema


class IndicatorsService:
    """Service for managing indicators."""

    def __init__(self) -> None:
        self.jobs_service = JobsService()

    async def list_indicators(self) -> List[IndicatorBasic]:
        """List all available indicators from the registry."""
        indicators: List[IndicatorBasic] = []
        for indicator_id, (schema, _) in _INDICATORS.items():
            # Handle case where schema might be None
            if schema is None:
                indicators.append(
                    IndicatorBasic(
                        id=indicator_id,
                        name=indicator_id,  # Use ID as name
                        description="",  # Empty description
                        units="",  # Not available in schema
                        version="",  # No version
                        category=None,  # Not available in schema
                    )
                )
            else:
                # schema is an IndicatorSchema object, not a metadata dict
                indicators.append(
                    IndicatorBasic(
                        id=indicator_id,
                        name=schema.name,
                        description=schema.description,
                        units="",  # Not available in schema
                        version=schema.version,
                        category=None,  # Not available in schema
                    )
                )
        return indicators

    async def get_indicator(self, indicator_id: str) -> IndicatorBasic:
        """Get basic indicator info by ID or raise if not found."""
        if indicator_id not in _INDICATORS:
            raise ValueError(f"Indicator {indicator_id} not found")
        schema, _ = _INDICATORS[indicator_id]
        # schema is an IndicatorSchema object, access attributes directly
        return IndicatorBasic(
            id=indicator_id,
            name=schema.name,
            description=schema.description,
            units="",  # Not available in schema
            version=schema.version,
            category=None,  # Not available in schema
        )

    async def get_indicator_schema(self, indicator_id: str) -> IndicatorSchema:
        """Get the full indicator schema or raise a ValueError if not found."""
        try:
            schema = get_indicator_schema(indicator_id)
            return schema  # type: ignore[return-value]
        except Exception as e:
            raise ValueError(f"Schema for indicator {indicator_id} not found") from e

    async def run_indicator(
        self, indicator_id: str, request: RunIndicatorRequest
    ) -> str:
        """Create a job to run the indicator after validating existence."""
        if indicator_id not in _INDICATORS:
            raise ValueError(f"Indicator {indicator_id} not found")
        job_id = await self.jobs_service.create_job(indicator_id, request)
        return job_id
