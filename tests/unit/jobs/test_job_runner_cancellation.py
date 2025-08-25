import asyncio
import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from ghsci.api.services.job_runner import JobRunner
from ghsci.api.models import RunIndicatorRequest


class TestJobRunnerCancellation:
    """Test suite for enhanced job runner cancellation functionality."""

    @pytest.fixture
    def job_runner(self):
        """Create a fresh JobRunner instance."""
        return JobRunner()

    @pytest.fixture
    def sample_request(self):
        """Sample request for testing."""
        return RunIndicatorRequest(
            layers={"layer1": {"source_type": "file", "source_path": "/test/path"}},
            parameters={"param1": "value1"}
        )

    @pytest.mark.asyncio
    async def test_running_jobs_tracking(self, job_runner, sample_request):
        """Test that running jobs are properly tracked."""
        job_started = asyncio.Event()
        job_continue = asyncio.Event()
        
        async def controlled_job(*args):
            job_started.set()
            await job_continue.wait()
        
        with patch('ghsci.api.services.job_runner.execute_indicator_worker', side_effect=controlled_job):
            await job_runner.start()
            
            try:
                # Enqueue job
                job_runner.enqueue("job_1", "test_indicator", sample_request.model_dump())
                
                # Wait for job to start
                await asyncio.wait_for(job_started.wait(), timeout=1.0)
                
                # Verify job is tracked
                assert "job_1" in job_runner._running_jobs
                assert isinstance(job_runner._running_jobs["job_1"], asyncio.Task)
                
            finally:
                job_continue.set()
                await job_runner.stop()

    @pytest.mark.asyncio
    async def test_cancelled_jobs_tracking(self, job_runner):
        """Test that cancelled jobs are properly tracked."""
        await job_runner.start()
        
        try:
            # Cancel a job that hasn't been enqueued yet
            result = await job_runner.cancel_job("future_job")
            assert result is True
            assert "future_job" in job_runner._cancelled_jobs
            
        finally:
            await job_runner.stop()

    @pytest.mark.asyncio
    async def test_cancelled_job_cleanup(self, job_runner, sample_request):
        """Test that cancelled jobs are cleaned up when processed."""
        with patch('ghsci.api.services.job_runner.execute_indicator_worker') as mock_execute:
            await job_runner.start()
            
            try:
                # Pre-cancel a job
                await job_runner.cancel_job("job_1")
                assert "job_1" in job_runner._cancelled_jobs
                
                # Enqueue the cancelled job
                job_runner.enqueue("job_1", "test_indicator", sample_request.model_dump())
                
                # Wait for processing
                await asyncio.sleep(0.2)
                
                # Job should not have been executed
                mock_execute.assert_not_called()
                
                # Cancelled job should be cleaned up
                assert "job_1" not in job_runner._cancelled_jobs
                
            finally:
                await job_runner.stop()

    @pytest.mark.asyncio
    async def test_execute_job_method(self, job_runner, sample_request):
        """Test the _execute_job method directly."""
        with patch('ghsci.api.services.job_runner.execute_indicator_worker') as mock_execute:
            mock_execute.return_value = None
            
            # Test successful execution
            await job_runner._execute_job("job_1", "test_indicator", sample_request.model_dump())
            
            mock_execute.assert_called_once()
            args = mock_execute.call_args[0]
            assert args[0] == "job_1"
            assert args[1] == "test_indicator"
            assert isinstance(args[2], RunIndicatorRequest)

    @pytest.mark.asyncio
    async def test_execute_job_handles_cancellation(self, job_runner, sample_request):
        """Test that _execute_job handles cancellation properly."""
        async def cancelled_job(*args):
            raise asyncio.CancelledError()
        
        with patch('ghsci.api.services.job_runner.execute_indicator_worker', side_effect=cancelled_job):
            # Should propagate CancelledError
            with pytest.raises(asyncio.CancelledError):
                await job_runner._execute_job("job_1", "test_indicator", sample_request.model_dump())

    @pytest.mark.asyncio
    async def test_execute_job_handles_validation_errors(self, job_runner):
        """Test that _execute_job handles validation errors."""
        invalid_request = {"invalid": "data"}
        
        # Should handle validation error gracefully
        await job_runner._execute_job("job_1", "test_indicator", invalid_request)
        # No exception should be raised, error is logged

    @pytest.mark.asyncio
    async def test_job_cleanup_after_completion(self, job_runner, sample_request):
        """Test that jobs are cleaned up after completion."""
        job_started = asyncio.Event()
        
        async def quick_job(*args):
            job_started.set()
            return None
        
        with patch('ghsci.api.services.job_runner.execute_indicator_worker', side_effect=quick_job):
            await job_runner.start()
            
            try:
                # Enqueue job
                job_runner.enqueue("job_1", "test_indicator", sample_request.model_dump())
                
                # Wait for job to start and complete
                await asyncio.wait_for(job_started.wait(), timeout=1.0)
                await asyncio.sleep(0.1)  # Allow cleanup
                
                # Job should be removed from running jobs
                assert "job_1" not in job_runner._running_jobs
                
            finally:
                await job_runner.stop()

    @pytest.mark.asyncio
    async def test_job_cleanup_after_cancellation(self, job_runner, sample_request):
        """Test that jobs are cleaned up after cancellation."""
        job_started = asyncio.Event()
        job_cancelled = asyncio.Event()
        
        async def cancellable_job(*args):
            job_started.set()
            try:
                await asyncio.sleep(10)  # Long running
            except asyncio.CancelledError:
                job_cancelled.set()
                raise
        
        with patch('ghsci.api.services.job_runner.execute_indicator_worker', side_effect=cancellable_job):
            await job_runner.start()
            
            try:
                # Enqueue job
                job_runner.enqueue("job_1", "test_indicator", sample_request.model_dump())
                
                # Wait for job to start
                await asyncio.wait_for(job_started.wait(), timeout=1.0)
                
                # Cancel the job
                await job_runner.cancel_job("job_1")
                
                # Wait for cancellation to complete
                await asyncio.wait_for(job_cancelled.wait(), timeout=1.0)
                await asyncio.sleep(0.1)  # Allow cleanup
                
                # Job should be removed from running jobs
                assert "job_1" not in job_runner._running_jobs
                
            finally:
                await job_runner.stop()

    @pytest.mark.asyncio
    async def test_multiple_job_cancellation(self, job_runner, sample_request):
        """Test cancelling multiple jobs."""
        await job_runner.start()
        
        try:
            # Cancel multiple jobs
            results = []
            for i in range(5):
                result = await job_runner.cancel_job(f"job_{i}")
                results.append(result)
            
            # All should succeed
            assert all(results)
            
            # All should be tracked as cancelled
            for i in range(5):
                assert f"job_{i}" in job_runner._cancelled_jobs
                
        finally:
            await job_runner.stop()

    @pytest.mark.asyncio
    async def test_concurrent_cancellation_operations(self, job_runner):
        """Test concurrent cancellation operations."""
        await job_runner.start()
        
        try:
            # Perform concurrent cancellations
            tasks = [
                job_runner.cancel_job(f"job_{i}")
                for i in range(10)
            ]
            
            results = await asyncio.gather(*tasks)
            
            # All should succeed
            assert all(results)
            
            # All should be tracked
            for i in range(10):
                assert f"job_{i}" in job_runner._cancelled_jobs
                
        finally:
            await job_runner.stop()
