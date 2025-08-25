import asyncio
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from ghsci.api.services.job_runner import JobRunner
from ghsci.api.models import RunIndicatorRequest


@pytest.fixture
def job_runner():
    """Create a fresh JobRunner instance for each test."""
    return JobRunner()


@pytest.fixture
def sample_request_dict():
    """Sample request data for testing."""
    return {
        "layers": {
            "layer1": {
                "source_type": "file", 
                "source_path": "/test/path"
            }
        },
        "parameters": {"param1": "value1"}
    }


class TestJobRunner:
    """Test suite for JobRunner class."""

    @pytest.mark.asyncio
    async def test_start_creates_consumer_task(self, job_runner):
        """Test that start() creates and starts the consumer task."""
        assert job_runner._consumer_task is None
        
        await job_runner.start()
        
        assert job_runner._consumer_task is not None
        assert not job_runner._consumer_task.done()
        assert not job_runner._stopped.is_set()
        
        # Cleanup
        await job_runner.stop()

    @pytest.mark.asyncio
    async def test_start_is_idempotent(self, job_runner):
        """Test that multiple calls to start() don't create multiple tasks."""
        await job_runner.start()
        first_task = job_runner._consumer_task
        
        await job_runner.start()
        second_task = job_runner._consumer_task
        
        assert first_task is second_task
        
        # Cleanup
        await job_runner.stop()

    @pytest.mark.asyncio
    async def test_stop_cancels_consumer_task(self, job_runner):
        """Test that stop() properly cancels the consumer task."""
        await job_runner.start()
        assert job_runner._consumer_task is not None
        
        await job_runner.stop()
        
        assert job_runner._consumer_task is None
        assert job_runner._stopped.is_set()

    @pytest.mark.asyncio
    async def test_stop_when_not_started(self, job_runner):
        """Test that stop() handles case when runner was never started."""
        await job_runner.stop()  # Should not raise exception
        assert job_runner._consumer_task is None

    def test_enqueue_when_not_started(self, job_runner, sample_request_dict):
        """Test that enqueue() raises error when consumer is not running."""
        with pytest.raises(RuntimeError, match="Job runner is not active"):
            job_runner.enqueue("job_1", "test_indicator", sample_request_dict)

    @pytest.mark.asyncio
    async def test_enqueue_when_started(self, job_runner, sample_request_dict):
        """Test that enqueue() works when consumer is running."""
        await job_runner.start()
        
        # Should not raise exception
        job_runner.enqueue("job_1", "test_indicator", sample_request_dict)
        
        # Verify item was added to queue
        assert job_runner._queue.qsize() == 1
        
        # Cleanup
        await job_runner.stop()

    @pytest.mark.asyncio
    async def test_enqueue_queue_full(self, job_runner, sample_request_dict):
        """Test that enqueue() raises error when queue is full."""
        # Create runner with small queue for testing
        small_runner = JobRunner()
        small_runner._queue = asyncio.Queue(maxsize=1)
        
        await small_runner.start()
        
        # Fill the queue
        small_runner.enqueue("job_1", "test_indicator", sample_request_dict)
        
        # Next enqueue should fail
        with pytest.raises(RuntimeError, match="Job queue is full"):
            small_runner.enqueue("job_2", "test_indicator", sample_request_dict)
        
        # Cleanup
        await small_runner.stop()

    @patch('ghsci.api.services.job_runner.execute_indicator_worker')
    @pytest.mark.asyncio
    async def test_consumer_processes_jobs(self, mock_execute, job_runner, sample_request_dict):
        """Test that consumer properly processes enqueued jobs."""
        mock_execute.return_value = AsyncMock()
        
        await job_runner.start()
        job_runner.enqueue("job_1", "test_indicator", sample_request_dict)
        
        # Wait a bit for processing
        await asyncio.sleep(0.1)
        
        # Verify job was processed
        mock_execute.assert_called_once()
        args = mock_execute.call_args[0]
        assert args[0] == "job_1"
        assert args[1] == "test_indicator"
        assert isinstance(args[2], RunIndicatorRequest)
        
        # Cleanup
        await job_runner.stop()

    @patch('ghsci.api.services.job_runner.execute_indicator_worker')
    @pytest.mark.asyncio
    async def test_consumer_handles_job_execution_errors(self, mock_execute, job_runner, sample_request_dict):
        """Test that consumer handles job execution errors gracefully."""
        mock_execute.side_effect = Exception("Job execution failed")
        
        await job_runner.start()
        job_runner.enqueue("job_1", "test_indicator", sample_request_dict)
        
        # Wait a bit for processing
        await asyncio.sleep(0.1)
        
        # Consumer should still be running despite the error
        assert not job_runner._consumer_task.done()
        
        # Cleanup
        await job_runner.stop()

    @patch('ghsci.api.services.job_runner.RunIndicatorRequest')
    @pytest.mark.asyncio
    async def test_consumer_handles_validation_errors(self, mock_request, job_runner, sample_request_dict):
        """Test that consumer handles request validation errors."""
        mock_request.model_validate.side_effect = ValueError("Invalid request")
        
        await job_runner.start()
        job_runner.enqueue("job_1", "test_indicator", sample_request_dict)
        
        # Wait a bit for processing
        await asyncio.sleep(0.1)
        
        # Consumer should still be running despite validation error
        assert not job_runner._consumer_task.done()
        
        # Cleanup
        await job_runner.stop()

    @pytest.mark.asyncio
    async def test_graceful_shutdown_timeout(self, job_runner):
        """Test that stop() handles timeout gracefully."""
        await job_runner.start()
        
        # Mock a consumer that doesn't stop quickly
        original_consume = job_runner._consume
        async def slow_consume():
            try:
                await asyncio.sleep(10)  # Longer than timeout
            except asyncio.CancelledError:
                raise
        
        job_runner._consumer_task.cancel()
        job_runner._consumer_task = asyncio.create_task(slow_consume())
        
        # Should complete within reasonable time despite timeout
        await asyncio.wait_for(job_runner.stop(), timeout=6.0)
        
        assert job_runner._consumer_task is None

    @pytest.mark.asyncio
    async def test_multiple_jobs_processed_sequentially(self, job_runner, sample_request_dict):
        """Test that multiple jobs are processed in order."""
        with patch('ghsci.api.services.job_runner.execute_indicator_worker') as mock_execute:
            mock_execute.return_value = AsyncMock()
            
            await job_runner.start()
            
            # Enqueue multiple jobs
            for i in range(3):
                job_runner.enqueue(f"job_{i}", "test_indicator", sample_request_dict)
            
            # Wait for processing
            await asyncio.sleep(0.2)
            
            # All jobs should be processed
            assert mock_execute.call_count == 3
            
            # Cleanup
            await job_runner.stop()
