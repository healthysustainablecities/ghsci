import asyncio
import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from ghsci.api.services.job_runner import JobRunner
from ghsci.api.services.jobs_service import JobsService
from ghsci.api.models import RunIndicatorRequest


class TestJobCancellation:
    """Test suite for job cancellation functionality."""

    @pytest.fixture
    def job_runner(self):
        """Create a fresh JobRunner instance for each test."""
        return JobRunner()

    @pytest.fixture
    def sample_request(self):
        """Sample request for testing."""
        return RunIndicatorRequest(
            layers={"layer1": {"source_type": "file", "source_path": "/test/path"}},
            parameters={"param1": "value1"}
        )

    @pytest.mark.asyncio
    async def test_cancel_running_job(self, job_runner, sample_request):
        """Test cancelling a job that is currently running."""
        # Create a controlled event to manage job execution
        job_started = asyncio.Event()
        job_should_continue = asyncio.Event()
        
        async def controlled_job(*args):
            job_started.set()  # Signal that job has started
            await job_should_continue.wait()  # Wait for signal to continue/cancel
            
        with patch('ghsci.api.services.job_runner.execute_indicator_worker', side_effect=controlled_job):
            await job_runner.start()
            
            try:
                # Enqueue a job
                job_runner.enqueue("job_1", "test_indicator", sample_request.model_dump())
                
                # Wait for job to start
                await asyncio.wait_for(job_started.wait(), timeout=2.0)
                
                # Verify job is running
                assert "job_1" in job_runner._running_jobs
                
                # Cancel the job
                result = await job_runner.cancel_job("job_1")
                assert result is True
                
                # Allow some time for cancellation to take effect
                await asyncio.sleep(0.1)
                
                # Verify job is no longer running
                assert "job_1" not in job_runner._running_jobs
                
            finally:
                # Clean up: signal job to continue (though it should be cancelled)
                job_should_continue.set()
                await job_runner.stop()

    @pytest.mark.asyncio
    async def test_cancel_queued_job(self, job_runner, sample_request):
        """Test cancelling a job that is queued but not yet running."""
        # Create controlled events
        first_job_started = asyncio.Event()
        first_job_continue = asyncio.Event()
        
        async def controlled_first_job(*args):
            first_job_started.set()
            await first_job_continue.wait()
            
        with patch('ghsci.api.services.job_runner.execute_indicator_worker', side_effect=controlled_first_job):
            await job_runner.start()
            
            try:
                # Enqueue two jobs - second will be queued
                job_runner.enqueue("job_1", "test_indicator", sample_request.model_dump())
                job_runner.enqueue("job_2", "test_indicator", sample_request.model_dump())
                
                # Wait for first job to start
                await asyncio.wait_for(first_job_started.wait(), timeout=2.0)
                
                # Cancel the queued job
                result = await job_runner.cancel_job("job_2")
                assert result is True
                
                # Verify job_2 is marked for cancellation
                assert "job_2" in job_runner._cancelled_jobs
                
            finally:
                # Clean up
                first_job_continue.set()
                await job_runner.stop()

    @pytest.mark.asyncio
    async def test_cancel_nonexistent_job(self, job_runner):
        """Test cancelling a job that doesn't exist."""
        await job_runner.start()
        
        try:
            # Try to cancel a job that doesn't exist
            result = await job_runner.cancel_job("nonexistent_job")
            assert result is True  # Still returns True but marks for cancellation
        finally:
            await job_runner.stop()

    @pytest.mark.asyncio
    async def test_cancelled_job_skipped_execution(self, job_runner, sample_request):
        """Test that cancelled jobs are skipped when they reach execution."""
        with patch('ghsci.api.services.job_runner.execute_indicator_worker') as mock_execute:
            # Use AsyncMock for proper async behavior
            mock_execute.return_value = None
            
            await job_runner.start()
            
            try:
                # Pre-cancel a job
                await job_runner.cancel_job("job_1")
                
                # Enqueue the pre-cancelled job
                job_runner.enqueue("job_1", "test_indicator", sample_request.model_dump())
                
                # Wait for processing
                await asyncio.sleep(0.2)
                
                # Verify the job was not executed
                mock_execute.assert_not_called()
                
                # Verify job is removed from cancelled set
                assert "job_1" not in job_runner._cancelled_jobs
                
            finally:
                await job_runner.stop()

    @pytest.mark.asyncio
    async def test_jobs_service_cancel_integration(self):
        """Test that JobsService properly integrates with JobRunner cancellation."""
        with patch('ghsci.api.services.jobs_service.JobStore') as mock_job_store:
            with patch('ghsci.api.services.jobs_service.job_runner') as mock_job_runner:
                # Setup mocks
                mock_store_instance = AsyncMock()
                mock_job = MagicMock()
                mock_job.status = "running"
                mock_store_instance.get_job.return_value = mock_job
                mock_job_store.return_value.__aenter__.return_value = mock_store_instance
                
                mock_job_runner.cancel_job = AsyncMock(return_value=True)
                
                # Test cancellation
                service = JobsService()
                result = await service.cancel_job("job_1")
                
                # Verify integration
                assert result is True
                mock_job_runner.cancel_job.assert_called_once_with("job_1")
                assert mock_job.status == "cancelled"
                assert mock_job.error == "Job cancelled by user"
                mock_store_instance.update_job.assert_called_once_with(mock_job)

    @pytest.mark.asyncio
    async def test_jobs_service_cancel_completed_job(self):
        """Test that completed jobs cannot be cancelled."""
        with patch('ghsci.api.services.jobs_service.JobStore') as mock_job_store:
            # Setup mocks
            mock_store_instance = AsyncMock()
            mock_job = MagicMock()
            mock_job.status = "completed"
            mock_store_instance.get_job.return_value = mock_job
            mock_job_store.return_value.__aenter__.return_value = mock_store_instance
            
            # Test cancellation
            service = JobsService()
            result = await service.cancel_job("job_1")
            
            # Verify job was not cancelled
            assert result is False
            mock_store_instance.update_job.assert_not_called()
