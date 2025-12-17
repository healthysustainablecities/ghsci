"""Indicators service for managing indicator metadata and execution."""

from typing import List

from ghsci.api.models import IndicatorSchema
from ghsci.api.services.jobs_service import JobsService
from ghsci.spatial.indicators.registry import (
    get_indicator_schema,
    list_indicators,
    resolve_indicator_order,
)


class IndicatorsService:
    """Service for managing indicators."""

    def __init__(self) -> None:
        self.jobs_service = JobsService()

    async def list_indicators(self) -> List[IndicatorSchema]:
        """List all available indicators from the registry.

        Returns complete IndicatorSchema objects with all fields populated.
        Uses the same underlying data source as get_indicator_schema() to ensure
        both methods return identical schema structures.
        """
        # Get all complete schemas from registry in one efficient operation
        indicators_dict = list_indicators()
        # Convert dict values to list
        return list(indicators_dict.values())

    async def get_indicator_schema(
        self, indicator_id: str, include_dependencies: bool = False
    ) -> IndicatorSchema:
        """Get the full indicator schema.

        Args:
            indicator_id: The ID of the indicator to retrieve.

        Returns:
            The full IndicatorSchema with all fields populated.

        Raises:
            ValueError: If the indicator is not found.
        """
        try:
            schema = get_indicator_schema(indicator_id)

            # Work on a copy to avoid mutating registry objects
            base = schema.model_copy(deep=True)

            if not include_dependencies:
                base.prerequisite_schemas = None
                return base

            try:
                dep_order = resolve_indicator_order([indicator_id])
            except Exception:
                dep_order = [indicator_id]

            prereq_schemas = []
            for dep_id in dep_order:
                if dep_id == indicator_id:
                    continue
                try:
                    dep_schema = get_indicator_schema(dep_id)
                    prereq_schemas.append(dep_schema.model_copy(deep=True))
                except Exception:
                    continue

            base.prerequisite_schemas = prereq_schemas or None
            return base
        except Exception as e:
            raise ValueError(f"Indicator '{indicator_id}' not found") from e
