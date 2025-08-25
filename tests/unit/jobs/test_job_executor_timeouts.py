import asyncio
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
import os

from ghsci.api.services.job_executor import execute_indicator_worker
from ghsci.api.models import RunIndicatorRequest


class TestJobExecutorTimeouts:
    """Test suite for configurable timeout functionality."""

    @pytest.fixture
    def sample_request(self):
        """Sample request for testing."""
        return RunIndicatorRequest(
            layers={"layer1": {"source_type": "file", "source_path": "/test/path"}},
            parameters={"param1": "value1"}
        )

    @patch('ghsci.api.services.job_executor.settings')
    @patch('ghsci.api.services.job_executor.JobStore')
    @patch('ghsci.api.services.job_executor.job_event_bus')
    @patch('os.getenv')
    @pytest.mark.asyncio
    async def test_timeout_from_settings(self, mock_getenv, mock_event_bus, mock_job_store, mock_settings, sample_request):
        """Test that timeout is read from settings.core.job_timeout_seconds."""
        mock_settings.core.job_timeout_seconds = 3600  # 1 hour
        
        # Mock database operations
        mock_store_instance = AsyncMock()
        mock_job = MagicMock()
        mock_store_instance.get_job.return_value = mock_job
        mock_job_store.return_value.__aenter__.return_value = mock_store_instance
        
        # Mock event bus
        mock_event_bus.publish = AsyncMock(return_value=None)
        
        with patch('ghsci.api.services.job_executor.asyncio.wait_for') as mock_wait_for:
            with patch('ghsci.api.services.job_executor._execute_indicator_worker_impl') as mock_impl:
                mock_wait_for.side_effect = asyncio.TimeoutError()
                
                with pytest.raises(RuntimeError, match="timed out"):
                    await execute_indicator_worker("job_1", "test_indicator", sample_request)
                
                # Should use settings value
                mock_wait_for.assert_called_once()
                assert mock_wait_for.call_args[1]['timeout'] == 3600
                # Environment variable should not be checked
                mock_getenv.assert_not_called()

    @patch('ghsci.api.services.job_executor.settings')
    @patch('os.getenv')
    @pytest.mark.asyncio
    async def test_timeout_from_environment(self, mock_getenv, mock_settings, sample_request):
        """Test that timeout falls back to environment variable."""
        # Settings doesn't have job_timeout_seconds
        mock_settings.core = MagicMock()
        del mock_settings.core.job_timeout_seconds
        mock_getenv.return_value = "7200"  # 2 hours
        
        with patch('ghsci.api.services.job_executor.asyncio.wait_for') as mock_wait_for:
            with patch('ghsci.api.services.job_executor._execute_indicator_worker_impl') as mock_impl:
                mock_wait_for.side_effect = asyncio.TimeoutError()
                
                with pytest.raises(RuntimeError, match="timed out"):
                    await execute_indicator_worker("job_1", "test_indicator", sample_request)
                
                # Should use environment value
                mock_wait_for.assert_called_once()
                assert mock_wait_for.call_args[1]['timeout'] == 7200
                mock_getenv.assert_called_once_with('GHSCI_JOB_TIMEOUT', 1800)

    @patch('ghsci.api.services.job_executor.settings')
    @patch('os.getenv')
    @pytest.mark.asyncio
    async def test_timeout_uses_default(self, mock_getenv, mock_settings, sample_request):
        """Test that default timeout is used when neither settings nor env is set."""
        # Settings doesn't have job_timeout_seconds
        mock_settings.core = MagicMock()
        del mock_settings.core.job_timeout_seconds
        mock_getenv.return_value = "1800"  # Default returned by getenv
        
        with patch('ghsci.api.services.job_executor.asyncio.wait_for') as mock_wait_for:
            with patch('ghsci.api.services.job_executor._execute_indicator_worker_impl') as mock_impl:
                mock_wait_for.side_effect = asyncio.TimeoutError()
                
                with pytest.raises(RuntimeError, match="timed out"):
                    await execute_indicator_worker("job_1", "test_indicator", sample_request)
                
                # Should use default value
                mock_wait_for.assert_called_once()
                assert mock_wait_for.call_args[1]['timeout'] == 1800
                mock_getenv.assert_called_once_with('GHSCI_JOB_TIMEOUT', 1800)

    @patch('ghsci.api.services.job_executor.settings')
    @patch('ghsci.api.services.job_executor.JobStore')
    @patch('ghsci.api.services.job_executor.job_event_bus')
    @pytest.mark.asyncio
    async def test_timeout_error_handling(self, mock_event_bus, mock_job_store, mock_settings, sample_request):
        """Test that timeout errors are properly handled and logged."""
        mock_settings.core.job_timeout_seconds = 0.1  # Very short timeout
        
        mock_store_instance = AsyncMock()
        mock_job = MagicMock()
        mock_store_instance.get_job.return_value = mock_job
        mock_job_store.return_value.__aenter__.return_value = mock_store_instance
        
        # Use AsyncMock but make it return None to avoid coroutine warnings
        mock_event_bus.publish = AsyncMock(return_value=None)
        
        with patch('ghsci.api.services.job_executor._execute_indicator_worker_impl') as mock_impl:
            # Make implementation run longer than timeout
            async def slow_impl(*args):
                await asyncio.sleep(1.0)
            mock_impl.side_effect = slow_impl
            
            with pytest.raises(RuntimeError, match="timed out after 0.1 seconds"):
                await execute_indicator_worker("job_1", "test_indicator", sample_request)
            
            # Job should be marked as failed
            assert mock_job.status == "failed"
            assert "timed out" in mock_job.error
            
            # Error event should be published
            assert mock_event_bus.publish.called
            # Get the actual call arguments to verify the event
            call_args = mock_event_bus.publish.call_args
            error_event = call_args[0][0]  # First positional argument
            assert error_event.type == "error"
            assert "timed out" in error_event.data["error"]

    @patch('ghsci.api.services.job_executor.settings')
    @pytest.mark.asyncio
    async def test_timeout_with_successful_completion(self, mock_settings, sample_request):
        """Test that jobs completing within timeout work normally."""
        mock_settings.core.job_timeout_seconds = 5.0  # Generous timeout
        
        with patch('ghsci.api.services.job_executor._execute_indicator_worker_impl') as mock_impl:
            # Fast completion
            mock_impl.return_value = None
            
            # Should not raise timeout error
            await execute_indicator_worker("job_1", "test_indicator", sample_request)
            
            # Implementation should have been called
            mock_impl.assert_called_once()

    @patch('ghsci.api.services.job_executor.settings')
    @patch('os.getenv')
    @pytest.mark.asyncio
    async def test_environment_variable_parsing(self, mock_getenv, mock_settings, sample_request):
        """Test that environment variable is properly parsed as integer."""
        mock_settings.core = MagicMock()
        del mock_settings.core.job_timeout_seconds
        mock_getenv.return_value = "invalid_number"
        
        with patch('ghsci.api.services.job_executor.asyncio.wait_for') as mock_wait_for:
            with patch('ghsci.api.services.job_executor._execute_indicator_worker_impl'):
                mock_wait_for.side_effect = asyncio.TimeoutError()
                
                # Should handle invalid env var gracefully and raise ValueError
                with pytest.raises(ValueError):
                    await execute_indicator_worker("job_1", "test_indicator", sample_request)

    @patch('ghsci.api.services.job_executor.settings')
    @pytest.mark.asyncio
    async def test_timeout_with_cancellation(self, mock_settings, sample_request):
        """Test that timeout works properly with job cancellation."""
        mock_settings.core.job_timeout_seconds = 0.1
        
        with patch('ghsci.api.services.job_executor._execute_indicator_worker_impl') as mock_impl:
            # Simulate cancellation during execution
            async def cancelled_impl(*args):
                await asyncio.sleep(0.05)  # Half the timeout
                raise asyncio.CancelledError()
            
            mock_impl.side_effect = cancelled_impl
            
            # Should raise CancelledError, not TimeoutError
            with pytest.raises(asyncio.CancelledError):
                await execute_indicator_worker("job_1", "test_indicator", sample_request)
