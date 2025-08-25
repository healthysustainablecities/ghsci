import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from ghsci.api.services.indicators_service import IndicatorsService
from ghsci.api.models import RunIndicatorRequest, IndicatorBasic, IndicatorSchema


class TestIndicatorsServiceIntegration:
    """Test suite for IndicatorsService integration with job system."""

    @pytest.fixture
    def service(self):
        """Create IndicatorsService instance."""
        return IndicatorsService()

    @pytest.fixture
    def sample_request(self):
        """Sample request for testing."""
        return RunIndicatorRequest(
            layers={"layer1": {"source_type": "file", "source_path": "/test/path"}},
            parameters={"param1": "value1"}
        )

    @patch('ghsci.api.services.indicators_service._INDICATORS')
    @pytest.mark.asyncio
    async def test_list_indicators_returns_registry_data(self, mock_indicators, service):
        """Test that list_indicators returns data from the registry."""
        # Setup mock registry with IndicatorSchema objects
        mock_schema_1 = MagicMock(spec=IndicatorSchema)
        mock_schema_1.name = "Test Indicator 1"
        mock_schema_1.description = "Test desc 1"
        mock_schema_1.version = "1.0"
        
        mock_schema_2 = MagicMock(spec=IndicatorSchema)
        mock_schema_2.name = "Test Indicator 2"
        mock_schema_2.description = "Test desc 2"
        mock_schema_2.version = "1.0"
        
        mock_indicators.items.return_value = [
            ("indicator_1", (mock_schema_1, None)),
            ("indicator_2", (mock_schema_2, None)),
            ("indicator_3", (None, None))  # Test handling of missing metadata
        ]
        
        result = await service.list_indicators()
        
        assert len(result) == 3
        assert all(isinstance(indicator, IndicatorBasic) for indicator in result)
        
        # Check first indicator with full metadata
        assert result[0].id == "indicator_1"
        assert result[0].name == "Test Indicator 1"
        assert result[0].description == "Test desc 1"
        assert result[0].version == "1.0"
        assert result[0].units == ""  # Default empty units
        
        # Check second indicator with partial metadata
        assert result[1].id == "indicator_2"
        assert result[1].name == "Test Indicator 2"
        assert result[1].version == "1.0"
        assert result[1].units == ""  # Default empty units
        
        # Check third indicator with no metadata
        assert result[2].id == "indicator_3"
        assert result[2].name == "indicator_3"  # Uses ID as name
        assert result[2].description == ""
        assert result[2].units == ""  # Default empty units

    @patch('ghsci.api.services.indicators_service._INDICATORS')
    @pytest.mark.asyncio
    async def test_get_indicator_existing(self, mock_indicators, service):
        """Test getting an existing indicator."""
        mock_indicators.__contains__.return_value = True
        
        mock_schema = MagicMock(spec=IndicatorSchema)
        mock_schema.name = "Test Indicator"
        mock_schema.description = "Test"
        mock_schema.version = "1.0"
        
        mock_indicators.__getitem__.return_value = (mock_schema, None)
        
        result = await service.get_indicator("test_indicator")
        
        assert isinstance(result, IndicatorBasic)
        assert result.id == "test_indicator"
        assert result.name == "Test Indicator"
        assert result.units == ""  # Default empty units

    @patch('ghsci.api.services.indicators_service._INDICATORS')
    @pytest.mark.asyncio
    async def test_get_indicator_not_found(self, mock_indicators, service):
        """Test getting a non-existent indicator."""
        mock_indicators.__contains__.return_value = False
        
        with pytest.raises(ValueError, match="Indicator test_indicator not found"):
            await service.get_indicator("test_indicator")

    @patch('ghsci.api.services.indicators_service.get_indicator_schema')
    @pytest.mark.asyncio
    async def test_get_indicator_schema_success(self, mock_get_schema, service):
        """Test successful schema retrieval."""
        mock_schema = MagicMock()
        mock_get_schema.return_value = mock_schema
        
        result = await service.get_indicator_schema("test_indicator")
        
        assert result == mock_schema
        mock_get_schema.assert_called_once_with("test_indicator")

    @patch('ghsci.api.services.indicators_service.get_indicator_schema')
    @pytest.mark.asyncio
    async def test_get_indicator_schema_not_found(self, mock_get_schema, service):
        """Test schema retrieval for non-existent indicator."""
        mock_get_schema.side_effect = Exception("Schema not found")
        
        with pytest.raises(ValueError, match="Schema for indicator test_indicator not found"):
            await service.get_indicator_schema("test_indicator")

    @patch('ghsci.api.services.indicators_service._INDICATORS')
    @pytest.mark.asyncio
    async def test_run_indicator_creates_job(self, mock_indicators, service, sample_request):
        """Test that run_indicator creates a job via JobsService."""
        mock_indicators.__contains__.return_value = True
        
        with patch.object(service.jobs_service, 'create_job') as mock_create_job:
            mock_create_job.return_value = "job_123"
            
            result = await service.run_indicator("test_indicator", sample_request)
            
            assert result == "job_123"
            mock_create_job.assert_called_once_with("test_indicator", sample_request)

    @patch('ghsci.api.services.indicators_service._INDICATORS')
    @pytest.mark.asyncio
    async def test_run_indicator_validates_existence(self, mock_indicators, service, sample_request):
        """Test that run_indicator validates indicator existence."""
        mock_indicators.__contains__.return_value = False
        
        with pytest.raises(ValueError, match="Indicator test_indicator not found"):
            await service.run_indicator("test_indicator", sample_request)

    @pytest.mark.asyncio
    async def test_service_creates_jobs_service_instance(self):
        """Test that IndicatorsService properly initializes JobsService."""
        service = IndicatorsService()
        
        from ghsci.api.services.jobs_service import JobsService
        assert isinstance(service.jobs_service, JobsService)

    @patch('ghsci.api.services.indicators_service._INDICATORS')
    @pytest.mark.asyncio
    async def test_integration_full_workflow(self, mock_indicators, sample_request):
        """Test full workflow from indicator selection to job creation."""
        # Setup registry with IndicatorSchema objects
        mock_schema = MagicMock(spec=IndicatorSchema)
        mock_schema.name = "Test Indicator"
        mock_schema.description = "Test"
        mock_schema.version = "1.0"
        
        mock_indicators.__contains__.return_value = True
        mock_indicators.items.return_value = [
            ("test_indicator", (mock_schema, None))
        ]
        mock_indicators.__getitem__.return_value = (mock_schema, None)
        
        service = IndicatorsService()
        
        with patch.object(service.jobs_service, 'create_job') as mock_create_job:
            mock_create_job.return_value = "job_123"
            
            # List indicators
            indicators = await service.list_indicators()
            assert len(indicators) == 1
            assert indicators[0].id == "test_indicator"
            assert indicators[0].units == ""  # Default empty units
            
            # Get specific indicator
            indicator = await service.get_indicator("test_indicator")
            assert indicator.id == "test_indicator"
            assert indicator.units == ""  # Default empty units
            
            # Run indicator
            job_id = await service.run_indicator("test_indicator", sample_request)
            assert job_id == "job_123"
            
            # Verify job creation was called
            mock_create_job.assert_called_once_with("test_indicator", sample_request)
