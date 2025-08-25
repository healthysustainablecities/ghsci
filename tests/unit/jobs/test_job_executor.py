import asyncio
import pytest
from unittest.mock import AsyncMock, patch, MagicMock, mock_open
from pathlib import Path
from ghsci.api.services.job_executor import (
    ResultPathManager, 
    StepManager, 
    execute_indicator_worker
)
from ghsci.api.models import RunIndicatorRequest


@pytest.fixture
def sample_request():
    """Sample RunIndicatorRequest for testing."""
    return RunIndicatorRequest(
        layers={"layer1": {"source_type": "file", "source_path": "/test/path"}},
        parameters={"param1": "value1"}
    )


class TestResultPathManager:
    """Test suite for ResultPathManager class."""

    @patch('ghsci.api.services.job_executor.settings')
    def test_init_with_default_region(self, mock_settings):
        """Test initialization with default region from settings."""
        mock_settings.user.region = "test_region"
        mock_settings.user.output_dir = Path("/test/output")
        
        rpm = ResultPathManager()
        
        assert rpm._region == "test_region"
        assert rpm._output_dir == Path("/test/output")

    @patch('ghsci.api.services.job_executor.settings')
    def test_init_with_custom_region(self, mock_settings):
        """Test initialization with custom region."""
        mock_settings.user.output_dir = Path("/test/output")
        
        rpm = ResultPathManager(region="custom_region")
        
        assert rpm._region == "custom_region"

    @patch('ghsci.api.services.job_executor.settings')
    def test_get_job_output_dir(self, mock_settings):
        """Test job output directory creation."""
        mock_settings.user.region = "test_region"
        mock_settings.user.output_dir = Path("/test/output")
        
        rpm = ResultPathManager()
        
        with patch.object(Path, 'mkdir') as mock_mkdir:
            result = rpm.get_job_output_dir("job_123", "test_indicator")
            
            expected_path = Path("/test/output/test_region/indicators/test_indicator/job_job_123")
            assert result == expected_path
            mock_mkdir.assert_called_once_with(parents=True, exist_ok=True)

    @patch('ghsci.api.services.job_executor.settings')
    def test_make_output_file(self, mock_settings):
        """Test output file path creation."""
        mock_settings.user.region = "test_region"
        mock_settings.user.output_dir = Path("/test/output")
        
        rpm = ResultPathManager()
        
        with patch.object(Path, 'mkdir'):
            result = rpm.make_output_file("job_123", "test_indicator", "result.json")
            
            expected_path = Path("/test/output/test_region/indicators/test_indicator/job_job_123/result.json")
            assert result == expected_path


class TestStepManager:
    """Test suite for StepManager class."""

    def test_init_with_empty_steps(self):
        """Test that initialization fails with empty steps list."""
        with pytest.raises(ValueError, match="steps must be a non-empty list"):
            StepManager("job_1", [])

    def test_init_with_valid_steps(self):
        """Test successful initialization."""
        steps = ["step1", "step2", "step3"]
        sm = StepManager("job_1", steps)
        
        assert sm.job_id == "job_1"
        assert sm.steps == steps
        assert sm.step_index == -1

    @patch('ghsci.api.services.job_executor.JobStore')
    @patch('ghsci.api.services.job_executor.job_event_bus')
    @pytest.mark.asyncio
    async def test_next_step_success(self, mock_event_bus, mock_job_store):
        """Test successful step progression."""
        mock_store_instance = AsyncMock()
        mock_job = MagicMock()
        mock_job.status = "running"
        mock_job.progress = 0.0
        mock_store_instance.get_job.return_value = mock_job
        mock_job_store.return_value.__aenter__.return_value = mock_store_instance
        
        # Mock event bus publish as async
        mock_event_bus.publish = AsyncMock()
        
        steps = ["step1", "step2", "step3"]
        sm = StepManager("job_1", steps)
        
        await sm.next_step("step2", "Test message")
        
        assert sm.step_index == 1
        assert mock_job.progress == 2/3  # (1+1)/3
        mock_store_instance.update_job.assert_called_once_with(mock_job)
        # Check that publish was called three times (status + progress + log events) without awaiting
        assert mock_event_bus.publish.call_count == 3

    @pytest.mark.asyncio
    async def test_next_step_unknown_step(self):
        """Test that unknown step raises ValueError."""
        steps = ["step1", "step2", "step3"]
        sm = StepManager("job_1", steps)
        
        with pytest.raises(ValueError, match="Unknown step 'unknown'"):
            await sm.next_step("unknown")

    @patch('ghsci.api.services.job_executor.JobStore')
    @patch('ghsci.api.services.job_executor.job_event_bus')
    @pytest.mark.asyncio
    async def test_next_step_backwards_ignored(self, mock_event_bus, mock_job_store):
        """Test that backwards step movement is ignored."""
        mock_store_instance = AsyncMock()
        mock_job = MagicMock()
        mock_store_instance.get_job.return_value = mock_job
        mock_job_store.return_value.__aenter__.return_value = mock_store_instance
        
        steps = ["step1", "step2", "step3"]
        sm = StepManager("job_1", steps)
        sm.step_index = 2  # Already at step3
        
        await sm.next_step("step1")  # Try to go backwards
        
        assert sm.step_index == 2  # Should not change
        mock_store_instance.update_job.assert_not_called()

    @patch('ghsci.api.services.job_executor.JobLogStore')
    @patch('ghsci.api.services.job_executor.job_event_bus')
    @pytest.mark.asyncio
    async def test_log_message(self, mock_event_bus, mock_log_store):
        """Test logging functionality."""
        mock_log_instance = AsyncMock()
        mock_log_store.return_value.__aenter__.return_value = mock_log_instance
        
        # Mock event bus publish as async
        mock_event_bus.publish = AsyncMock()
        
        sm = StepManager("job_1", ["step1"])
        
        await sm.log("Test message", "info", {"key": "value"})
        
        mock_log_instance.write_log_line.assert_called_once_with("job_1", "Test message")
        # Check that publish was called without awaiting
        assert mock_event_bus.publish.called


class TestExecuteIndicatorWorker:
    """Test suite for execute_indicator_worker function."""

    @patch('ghsci.api.services.job_executor._INDICATORS', {"test_indicator": (None, MagicMock())})
    @patch('ghsci.api.services.job_executor.get_indicator_schema')
    @patch('ghsci.api.services.job_executor.LayerLoaderFactory')
    @patch('ghsci.api.services.job_executor.JobStore')
    @patch('ghsci.api.services.job_executor.JobLogStore')
    @patch('ghsci.api.services.job_executor.job_event_bus')
    @pytest.mark.asyncio
    async def test_successful_execution(self, mock_event_bus, mock_log_store, mock_job_store,
                                      mock_loader_factory, mock_get_schema, sample_request):
        """Test successful indicator execution."""
        # Setup mocks
        mock_schema = MagicMock()
        mock_schema.input_layers = {"layer1": MagicMock()}
        mock_get_schema.return_value = mock_schema
        
        mock_loader = MagicMock()
        mock_layer = MagicMock()
        mock_loader.load_layer.return_value = mock_layer
        mock_loader_factory.return_value = mock_loader
        
        # Mock indicator function
        mock_result = MagicMock()
        mock_result.to_dict.return_value = {"test": "data"}
        mock_indicator = MagicMock(return_value=mock_result)
        
        # Setup job store
        mock_store_instance = AsyncMock()
        mock_job = MagicMock()
        mock_store_instance.get_job.return_value = mock_job
        mock_job_store.return_value.__aenter__.return_value = mock_store_instance
        
        # Setup log store
        mock_log_instance = AsyncMock()
        mock_log_store.return_value.__aenter__.return_value = mock_log_instance
        
        # Setup event bus
        mock_event_bus.publish = AsyncMock()
        
        with patch('ghsci.api.services.job_executor._INDICATORS', {"test_indicator": (None, mock_indicator)}):
            with patch('builtins.open', mock_open()):
                with patch('ghsci.api.services.job_executor.ResultPathManager') as mock_rpm_class:
                    mock_rpm = MagicMock()
                    mock_rpm.get_job_output_dir.return_value = Path("/test/output")
                    mock_rpm_class.return_value = mock_rpm
                    
                    await execute_indicator_worker("job_1", "test_indicator", sample_request)
        
        # Verify indicator was called
        mock_indicator.assert_called_once()
        
        # Verify job completion
        assert mock_job.status == "completed"
        assert mock_job.outputs is not None

    @patch('ghsci.api.services.job_executor.JobLogStore')
    @patch('ghsci.api.services.job_executor.job_event_bus')
    @pytest.mark.asyncio
    async def test_indicator_not_found(self, mock_event_bus, mock_log_store, sample_request):
        """Test handling of non-existent indicator."""
        # Setup log store mock
        mock_log_instance = AsyncMock()
        mock_log_store.return_value.__aenter__.return_value = mock_log_instance
        
        # Setup event bus mock
        mock_event_bus.publish = AsyncMock()
        
        with patch('ghsci.api.services.job_executor._INDICATORS', {}):
            with patch('ghsci.api.services.job_executor.JobStore') as mock_job_store:
                mock_store_instance = AsyncMock()
                mock_job = MagicMock()
                mock_store_instance.get_job.return_value = mock_job
                mock_job_store.return_value.__aenter__.return_value = mock_store_instance
                
                await execute_indicator_worker("job_1", "nonexistent", sample_request)
                
                assert mock_job.status == "failed"
                assert "not found" in mock_job.error

    @patch('ghsci.api.services.job_executor._INDICATORS', {"test_indicator": (None, MagicMock())})
    @patch('ghsci.api.services.job_executor.get_indicator_schema')
    @patch('ghsci.api.services.job_executor.LayerLoaderFactory')
    @patch('ghsci.api.services.job_executor.JobStore')
    @patch('ghsci.api.services.job_executor.JobLogStore')
    @patch('ghsci.api.services.job_executor.job_event_bus')
    @pytest.mark.asyncio
    async def test_missing_layer_source(self, mock_event_bus, mock_log_store, mock_job_store, 
                                       mock_loader_factory, mock_get_schema):
        """Test handling of missing layer source."""
        # Setup schema with required layer
        mock_schema = MagicMock()
        mock_schema.input_layers = {"required_layer": MagicMock()}
        mock_get_schema.return_value = mock_schema
        
        # Request missing the required layer
        request = RunIndicatorRequest(
            layers={"other_layer": {"source_type": "file", "source_path": "/test"}},
            parameters={}
        )
        
        mock_store_instance = AsyncMock()
        mock_job = MagicMock()
        mock_store_instance.get_job.return_value = mock_job
        mock_job_store.return_value.__aenter__.return_value = mock_store_instance
        
        # Setup log store mock
        mock_log_instance = AsyncMock()
        mock_log_store.return_value.__aenter__.return_value = mock_log_instance
        
        # Mock event bus as async
        mock_event_bus.publish = AsyncMock()
        
        await execute_indicator_worker("job_1", "test_indicator", request)
        
        assert mock_job.status == "failed"
        assert "Missing layer source" in mock_job.error

    @patch('ghsci.api.services.job_executor._INDICATORS', {"test_indicator": (None, MagicMock())})
    @patch('ghsci.api.services.job_executor.get_indicator_schema')
    @patch('ghsci.api.services.job_executor.LayerLoaderFactory')
    @patch('ghsci.api.services.job_executor.JobStore')
    @patch('ghsci.api.services.job_executor.JobLogStore')
    @patch('ghsci.api.services.job_executor.job_event_bus')
    @pytest.mark.asyncio
    async def test_output_saving_failure(self, mock_event_bus, mock_log_store, mock_job_store, 
                                        mock_loader_factory, mock_get_schema, sample_request):
        """Test handling when all output saving methods fail."""
        # Setup mocks for successful execution up to saving
        mock_schema = MagicMock()
        mock_schema.input_layers = {"layer1": MagicMock()}
        mock_get_schema.return_value = mock_schema
        
        mock_loader = MagicMock()
        mock_layer = MagicMock()
        mock_loader.load_layer.return_value = mock_layer
        mock_loader_factory.return_value = mock_loader
        
        # Mock indicator that returns result that can't be serialized
        mock_result = MagicMock()
        # Remove to_dict method to prevent JSON serialization
        if hasattr(mock_result, 'to_dict'):
            del mock_result.to_dict
        # Make it not a recognized geospatial type
        mock_result.__class__.__name__ = 'UnsaveableResult'
        mock_indicator = MagicMock(return_value=mock_result)
        
        mock_store_instance = AsyncMock()
        mock_job = MagicMock()
        mock_store_instance.get_job.return_value = mock_job
        mock_job_store.return_value.__aenter__.return_value = mock_store_instance
        
        # Setup log store mock
        mock_log_instance = AsyncMock()
        mock_log_store.return_value.__aenter__.return_value = mock_log_instance
        
        # Setup event bus mock
        mock_event_bus.publish = AsyncMock()
        
        # Mock all saving methods to fail more selectively
        with patch('ghsci.api.services.job_executor._INDICATORS', {"test_indicator": (None, mock_indicator)}):
            # Mock specific imports without recursion issues
            with patch.dict('sys.modules', {'xarray': None, 'rioxarray': None, 'geopandas': None}):
                # Mock JSON dump to fail
                with patch('json.dump', side_effect=Exception("JSON serialization failed")):
                    with patch('ghsci.api.services.job_executor.ResultPathManager') as mock_rpm_class:
                        mock_rpm = MagicMock()
                        mock_rpm.get_job_output_dir.return_value = Path("/test/output")
                        mock_rpm_class.return_value = mock_rpm
                        
                        await execute_indicator_worker("job_1", "test_indicator", sample_request)
        
        assert mock_job.status == "failed"
        assert "Failed to save result" in mock_job.error
        
        assert mock_job.status == "failed"
        assert "Failed to save result" in mock_job.error
