"""Indicators service layer."""

from typing import List, Dict, Any
from ghsci.api.models import IndicatorBasic, IndicatorSchema


class IndicatorsService:
    """Service for managing indicators."""
    
    def __init__(self):
        pass
    
    async def list_indicators(self) -> List[IndicatorBasic]:
        """List all available indicators."""
        # TODO: Implement actual indicator listing
        return []
    
    async def get_indicator(self, indicator_id: str) -> IndicatorBasic:
        """Get indicator by ID."""
        # TODO: Implement actual indicator retrieval
        raise ValueError(f"Indicator {indicator_id} not found")
    
    async def get_indicator_schema(self, indicator_id: str) -> IndicatorSchema:
        """Get indicator schema by ID."""
        # TODO: Implement actual schema retrieval
        raise ValueError(f"Schema for indicator {indicator_id} not found")
    
    async def run_indicator(self, indicator_id: str, parameters: Dict[str, Any]) -> str:
        """Run an indicator computation."""
        # TODO: Implement actual indicator execution
        raise NotImplementedError("Indicator execution not implemented")
