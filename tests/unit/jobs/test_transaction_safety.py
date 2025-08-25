import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from ghsci.api.services.jobs_service import JobsService
from ghsci.api.models import RunIndicatorRequest


class TestTransactionSafety:
    """Test suite for transaction safety in job operations."""

    @pytest.fixture
    def sample_request(self):
        """Sample request for testing."""
        return RunIndicatorRequest(
            layers={"layer1": {"source_type": "file", "source_path": "/test/path"}},
            parameters={"param1": "value1"}
        )

    @pytest.mark.asyncio
    async def test_job_creation_rollback_on_log_failure(self, sample_request):
        """Test that job creation rolls back when log creation fails."""
        with patch('ghsci.api.services.jobs_service.JobStore') as mock_job_store:
            with patch('ghsci.api.services.jobs_service.JobLogStore') as mock_log_store:
                with patch('ghsci.api.services.jobs_service.job_runner') as mock_job_runner:
                    # Setup successful job creation
                    mock_job_store_instance = AsyncMock()
                    mock_job = MagicMock()
                    mock_job_store_instance.create_job.return_value = mock_job
                    mock_job_store.return_value.__aenter__.return_value = mock_job_store_instance
                    
                    # Setup log creation failure
                    mock_log_store_instance = AsyncMock()
                    mock_log_store_instance.create_log_entry.side_effect = Exception("Log creation failed")
                    mock_log_store.return_value.__aenter__.return_value = mock_log_store_instance
                    
                    service = JobsService()
                    
                    # Test that job creation fails and rolls back
                    with pytest.raises(Exception, match="Log creation failed"):
                        await service.create_job("test_indicator", sample_request)
                    
                    # Verify rollback was attempted
                    mock_job_store_instance.delete_job.assert_called_once()

    @pytest.mark.asyncio
    async def test_job_creation_rollback_on_enqueue_failure(self, sample_request):
        """Test that job creation rolls back when job enqueuing fails."""
        with patch('ghsci.api.services.jobs_service.JobStore') as mock_job_store:
            with patch('ghsci.api.services.jobs_service.JobLogStore') as mock_log_store:
                with patch('ghsci.api.services.jobs_service.job_runner') as mock_job_runner:
                    # Setup successful job and log creation
                    mock_job_store_instance = AsyncMock()
                    mock_job = MagicMock()
                    mock_job_store_instance.create_job.return_value = mock_job
                    mock_job_store.return_value.__aenter__.return_value = mock_job_store_instance
                    
                    mock_log_store_instance = AsyncMock()
                    mock_log_store.return_value.__aenter__.return_value = mock_log_store_instance
                    
                    # Setup enqueue failure
                    mock_job_runner.enqueue.side_effect = RuntimeError("Job runner not active")
                    
                    service = JobsService()
                    
                    # Test that job creation fails
                    with pytest.raises(RuntimeError, match="Job runner not active"):
                        await service.create_job("test_indicator", sample_request)
                    
                    # Verify job was marked as failed (not rolled back for enqueue failures)
                    assert mock_job.status == "failed"
                    assert mock_job.error == "Job runner not active"
                    mock_job_store_instance.update_job.assert_called_once_with(mock_job)

    @pytest.mark.asyncio
    async def test_successful_job_creation_no_rollback(self, sample_request):
        """Test that successful job creation doesn't trigger rollback."""
        with patch('ghsci.api.services.jobs_service.JobStore') as mock_job_store:
            with patch('ghsci.api.services.jobs_service.JobLogStore') as mock_log_store:
                with patch('ghsci.api.services.jobs_service.job_runner') as mock_job_runner:
                    with patch('ghsci.api.services.jobs_service.Path'):
                        # Setup all operations to succeed
                        mock_job_store_instance = AsyncMock()
                        mock_job = MagicMock()
                        mock_job_store_instance.create_job.return_value = mock_job
                        mock_job_store.return_value.__aenter__.return_value = mock_job_store_instance
                        
                        mock_log_store_instance = AsyncMock()
                        mock_log_store.return_value.__aenter__.return_value = mock_log_store_instance
                        
                        mock_job_runner.enqueue = MagicMock()  # Success
                        
                        service = JobsService()
                        
                        # Test successful creation
                        job_id = await service.create_job("test_indicator", sample_request)
                        
                        # Verify operations completed successfully
                        assert job_id is not None
                        mock_job_store_instance.create_job.assert_called_once()
                        mock_log_store_instance.create_log_entry.assert_called_once()
                        mock_job_runner.enqueue.assert_called_once()
                        
                        # Verify no rollback operations were called
                        mock_job_store_instance.delete_job.assert_not_called()
                        mock_log_store_instance.delete_log_by_job_id.assert_not_called()

    @pytest.mark.asyncio
    async def test_rollback_failures_are_handled_gracefully(self, sample_request):
        """Test that failures during rollback don't mask original errors."""
        with patch('ghsci.api.services.jobs_service.JobStore') as mock_job_store:
            with patch('ghsci.api.services.jobs_service.JobLogStore') as mock_log_store:
                # Setup job creation success
                mock_job_store_instance = AsyncMock()
                mock_job = MagicMock()
                mock_job_store_instance.create_job.return_value = mock_job
                # Make rollback also fail
                mock_job_store_instance.delete_job.side_effect = Exception("Rollback failed")
                mock_job_store.return_value.__aenter__.return_value = mock_job_store_instance
                
                # Setup log creation failure (triggers rollback)
                mock_log_store_instance = AsyncMock()
                mock_log_store_instance.create_log_entry.side_effect = Exception("Original error")
                mock_log_store.return_value.__aenter__.return_value = mock_log_store_instance
                
                service = JobsService()
                
                # Test that original error is preserved despite rollback failure
                with pytest.raises(Exception, match="Original error"):
                    await service.create_job("test_indicator", sample_request)
                
                # Verify rollback was attempted despite failing
                mock_job_store_instance.delete_job.assert_called_once()
