import asyncio
import pytest
from unittest.mock import AsyncMock, patch, MagicMock, mock_open
from pathlib import Path
from datetime import datetime, timezone

from ghsci.api.services.job_logs_store import JobLogStore
from ghsci.api.models import JobLog


class TestJobLogsStore:
    """Test suite for JobLogStore simplified logging functionality."""

    @pytest.fixture
    def log_store(self):
        """Create JobLogStore instance with mocked connection manager."""
        with patch('ghsci.api.services.job_logs_store.configure_connection'), \
             patch('ghsci.api.services.job_logs_store.execute'), \
             patch('ghsci.api.services.job_logs_store.execute_write'):
            store = JobLogStore()
            return store

    @pytest.fixture
    def mock_log_entry(self):
        """Mock log entry."""
        return JobLog(
            id="log_123",
            job_id="job_123",
            log_path="/test/job_123.log",
            created_at=datetime.now(timezone.utc)
        )

    @pytest.mark.asyncio
    async def test_write_log_line_writes_directly(self, log_store, mock_log_entry):
        """Test that log writes go directly to file."""
        with patch.object(log_store, 'get_log_by_job_id', return_value=mock_log_entry):
            with patch('ghsci.api.services.job_logs_store.job_event_bus.publish') as mock_publish:
                with patch('builtins.open', mock_open()) as mock_file:
                    # Write multiple log lines
                    await log_store.write_log_line("job_123", "Line 1")
                    await log_store.write_log_line("job_123", "Line 2")
                    await log_store.write_log_line("job_123", "Line 3")

                    # Check that file was opened and written to multiple times
                    assert mock_file.call_count == 3
                    # Check that publish was called for each line
                    assert mock_publish.call_count == 3

    @pytest.mark.asyncio
    async def test_write_log_line_returns_when_no_log_entry(self, log_store):
        """Test that write_log_line returns when no log entry exists."""
        with patch.object(log_store, 'get_log_by_job_id', return_value=None):
            with patch.object(log_store, 'create_log_entry') as mock_create:
                with patch('ghsci.api.services.job_logs_store.job_event_bus.publish') as mock_publish:
                    # Should return early without creating log entry
                    await log_store.write_log_line("job_123", "Test line")

                    # Should not create new log entry
                    mock_create.assert_not_called()
                    # Should not publish event
                    mock_publish.assert_not_called()

    @pytest.mark.asyncio
    async def test_write_log_line_handles_publish_errors(self, log_store, mock_log_entry):
        """Test that event publish errors don't break log writing."""
        with patch.object(log_store, 'get_log_by_job_id', return_value=mock_log_entry):
            with patch('ghsci.api.services.job_logs_store.job_event_bus.publish', side_effect=Exception("Publish failed")):
                with patch('builtins.open', mock_open()) as mock_file:
                    # Should not raise exception
                    await log_store.write_log_line("job_123", "Test line")

                    # File should still be written to
                    mock_file.assert_called_once()

    @pytest.mark.asyncio
    async def test_concurrent_writes_to_same_job(self, log_store, mock_log_entry):
        """Test concurrent writes to the same job."""
        with patch.object(log_store, 'get_log_by_job_id', return_value=mock_log_entry):
            with patch('ghsci.api.services.job_logs_store.job_event_bus.publish'):
                with patch('builtins.open', mock_open()) as mock_file:
                    # Simulate concurrent writes
                    tasks = [
                        log_store.write_log_line("job_123", f"Line {i}")
                        for i in range(5)
                    ]

                    await asyncio.gather(*tasks)

                    # File should be opened 5 times
                    assert mock_file.call_count == 5

    @pytest.mark.asyncio
    async def test_context_manager_behavior(self, log_store):
        """Test that context manager works properly."""
        # Test that context manager can be entered and exited
        async with log_store:
            assert log_store is not None
        
        # Test that context manager can be used multiple times
        async with log_store:
            assert log_store is not None

    @pytest.mark.asyncio
    async def test_create_log_entry(self, log_store):
        """Test creating a log entry."""
        with patch('ghsci.api.services.job_logs_store.execute_write') as mock_execute:
            with patch('ghsci.api.services.job_logs_store.uuid.uuid4', return_value="test-uuid"):
                # Create a fixed datetime for testing
                fixed_datetime = datetime(2023, 1, 1, tzinfo=timezone.utc)
                
                with patch('ghsci.api.services.job_logs_store.datetime') as mock_datetime:
                    mock_datetime.now.return_value = fixed_datetime
                    
                    result = await log_store.create_log_entry("job_123", "/test/path.log")
                    
                    assert result.id == "test-uuid"
                    assert result.job_id == "job_123"
                    assert result.log_path == "/test/path.log"
                    mock_execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_log_by_job_id(self, log_store):
        """Test retrieving a log entry by job ID."""
        mock_row = ("log_123", "job_123", "/test/path.log", datetime(2023, 1, 1, tzinfo=timezone.utc))
        
        with patch('ghsci.api.services.job_logs_store.execute') as mock_execute:
            mock_execute.return_value.fetchone.return_value = mock_row
            
            result = await log_store.get_log_by_job_id("job_123")
            
            assert result is not None
            assert result.id == "log_123"
            assert result.job_id == "job_123"

    @pytest.mark.asyncio
    async def test_get_log_by_job_id_not_found(self, log_store):
        """Test retrieving a non-existent log entry."""
        with patch('ghsci.api.services.job_logs_store.execute') as mock_execute:
            mock_execute.return_value.fetchone.return_value = None
            
            result = await log_store.get_log_by_job_id("job_123")
            
            assert result is None

    @pytest.mark.asyncio
    async def test_delete_log_by_job_id(self, log_store):
        """Test deleting a log entry."""
        with patch('ghsci.api.services.job_logs_store.execute_write') as mock_execute:
            await log_store.delete_log_by_job_id("job_123")
            
            mock_execute.assert_called_once()
