"""Results service layer."""

from typing import List, Dict, Any
from ghsci.api.models import ResultItem


class ResultsService:
    """Service for managing results."""
    
    def __init__(self):
        pass
    
    async def list_results(self) -> List[ResultItem]:
        """List all results."""
        # TODO: Implement actual results listing
        return []
    
    async def get_job_results(self, job_id: str) -> List[ResultItem]:
        """Get results for a specific job."""
        # TODO: Implement actual job results retrieval
        return []
    
    async def get_result_metadata(self, result_path: str) -> Dict[str, Any]:
        """Get metadata for a specific result."""
        # TODO: Implement actual metadata retrieval
        return {}
