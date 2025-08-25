import asyncio
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from pathlib import Path

from ghsci.api.services.job_executor import execute_indicator_worker
from ghsci.api.models import RunIndicatorRequest


class TestJobTimeouts:
    """Test suite for job timeout functionality."""

    @pytest.fixture
    def sample_request(self):
        """Sample request for testing."""
        return RunIndicatorRequest(
            layers={"layer1": {"source_type": "file", "source_path": "/test/path"}},
            parameters={"param1": "value1"}
        )

    @patch('ghsci.api.services.job_executor.settings')
    @patch('ghsci.api.services.job_executor._INDICATORS', {"test_indicator": (None, MagicMock())})
    @patch('ghsci.api.services.job_executor.get_indicator_schema')
    @patch('ghsci.api.services.job_executor.LayerLoaderFactory')
    @patch('ghsci.api.services.job_executor.JobStore')
    @patch('ghsci.api.services.job_executor.JobLogStore')
    @patch('ghsci.api.services.job_executor.job_event_bus')
    @pytest.mark.asyncio
    async def test_job_timeout_triggers(self, mock_event_bus, mock_log_store, mock_job_store,
                                      mock_loader_factory, mock_get_schema, mock_settings, sample_request):
        """Test that job timeout is triggered for long-running jobs."""
        # Set very short timeout for testing
        mock_settings.core.job_timeout_seconds = 0.1
        
        # Setup mocks
        mock_schema = MagicMock()
        mock_schema.input_layers = {"layer1": MagicMock()}
        mock_get_schema.return_value = mock_schema
        
        mock_loader = MagicMock()
        mock_layer = MagicMock()
        mock_loader.load_layer.return_value = mock_layer
        mock_loader_factory.return_value = mock_loader
        
        # Mock indicator that takes too long
        async def slow_indicator(*args, **kwargs):
            await asyncio.sleep(1.0)  # Longer than timeout
            return {"result": "data"}
        
        mock_indicator = MagicMock(side_effect=slow_indicator)
        
        mock_store_instance = AsyncMock()
        mock_job = MagicMock()
        mock_store_instance.get_job.return_value = mock_job
        mock_job_store.return_value.__aenter__.return_value = mock_store_instance
        
        mock_log_instance = AsyncMock()
        mock_log_store.return_value.__aenter__.return_value = mock_log_instance
        
        mock_event_bus.publish = AsyncMock()
        
        # Test timeout
        with patch('ghsci.api.services.job_executor._INDICATORS', {"test_indicator": (None, mock_indicator)}):
            with pytest.raises(RuntimeError, match="timed out"):
                await execute_indicator_worker("job_1", "test_indicator", sample_request)
        
        # Verify job was marked as failed
        assert mock_job.status == "failed"
        assert "timed out" in mock_job.error

    @patch('ghsci.api.services.job_executor.settings')
    @patch('ghsci.api.services.job_executor._INDICATORS', {"test_indicator": (None, MagicMock())})
    @patch('ghsci.api.services.job_executor.get_indicator_schema')
    @patch('ghsci.api.services.job_executor.LayerLoaderFactory')
    @patch('ghsci.api.services.job_executor.JobStore')
    @patch('ghsci.api.services.job_executor.JobLogStore')
    @patch('ghsci.api.services.job_executor.job_event_bus')
    @pytest.mark.asyncio
    async def test_job_completes_within_timeout(self, mock_event_bus, mock_log_store, mock_job_store,
                                              mock_loader_factory, mock_get_schema, mock_settings, sample_request):
        """Test that jobs completing within timeout work normally."""
        # Set reasonable timeout
        mock_settings.core.job_timeout_seconds = 5.0
        
        # Setup mocks for successful execution
        mock_schema = MagicMock()
        mock_schema.input_layers = {"layer1": MagicMock()}
        mock_get_schema.return_value = mock_schema
        
        mock_loader = MagicMock()
        mock_layer = MagicMock()
        mock_loader.load_layer.return_value = mock_layer
        mock_loader_factory.return_value = mock_loader
        
        # Mock fast indicator
        mock_result = MagicMock()
        mock_result.to_dict.return_value = {"result": "data"}
        mock_indicator = MagicMock(return_value=mock_result)
        
        mock_store_instance = AsyncMock()
        mock_job = MagicMock()
        mock_store_instance.get_job.return_value = mock_job
        mock_job_store.return_value.__aenter__.return_value = mock_store_instance
        
        mock_log_instance = AsyncMock()
        mock_log_store.return_value.__aenter__.return_value = mock_log_instance
        
        mock_event_bus.publish = AsyncMock()
        
        # Test successful completion
        with patch('ghsci.api.services.job_executor._INDICATORS', {"test_indicator": (None, mock_indicator)}):
            with patch('builtins.open', create=True) as mock_open:
                with patch('ghsci.api.services.job_executor.ResultPathManager') as mock_rpm_class:
                    with patch('json.dump') as mock_json_dump:
                        mock_rpm_instance = MagicMock()
                        mock_rpm_instance.get_job_output_dir.return_value = Path("/test/output")
                        mock_rpm_class.return_value = mock_rpm_instance
                        
                        # Mock file operations to succeed
                        mock_open.return_value.__enter__.return_value.write = MagicMock()
                        mock_json_dump.return_value = None
                        
                        # Should not raise timeout error
                        await execute_indicator_worker("job_1", "test_indicator", sample_request)
        
        # Verify job completed successfully
        assert mock_job.status == "completed"
        assert mock_job.outputs is not None

    @patch('ghsci.api.services.job_executor.settings')
    @pytest.mark.asyncio
    async def test_default_timeout_used_when_not_configured(self, mock_settings):
        """Test that default timeout is used when not configured."""
        # Remove timeout setting
        mock_settings.core = MagicMock()
        del mock_settings.core.job_timeout_seconds
        
        # Mock the implementation to check timeout value
        with patch('ghsci.api.services.job_executor.asyncio.wait_for') as mock_wait_for:
            mock_wait_for.side_effect = asyncio.TimeoutError()
            
            with patch('ghsci.api.services.job_executor._execute_indicator_worker_impl') as mock_impl:
                sample_request = RunIndicatorRequest(layers={}, parameters={})
                
                with pytest.raises(RuntimeError):
                    await execute_indicator_worker("job_1", "test_indicator", sample_request)
                
                # Verify default timeout was used (1800 seconds = 30 minutes)
                mock_wait_for.assert_called_once()
                args, kwargs = mock_wait_for.call_args
                assert kwargs['timeout'] == 1800
