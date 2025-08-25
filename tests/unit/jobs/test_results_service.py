import os
import json
import pytest
from unittest.mock import AsyncMock, patch, MagicMock, mock_open
from pathlib import Path
from datetime import datetime, timezone

from ghsci.api.services.results_service import ResultsService
from ghsci.api.models import ResultItem, JobResponse


class TestResultsService:
    """Test suite for ResultsService functionality."""

    @pytest.fixture
    def service(self):
        """Create ResultsService instance."""
        return ResultsService()

    @pytest.fixture
    def mock_completed_job(self):
        """Mock completed job with outputs."""
        now = datetime.now(timezone.utc)
        # Create a simple object with the attributes we need, not a full JobResponse
        job = MagicMock()
        job.id = "job_123"
        job.indicator_id = "test_indicator"
        job.status = "completed"
        job.progress = 1.0
        job.outputs = {
            "geotiff": "/test/output/result.tif",
            "json": "/test/output/result.json"
        }
        job.created_at = now
        job.parameters = {}
        job.layers = {}
        return job

    @pytest.mark.asyncio
    async def test_list_results_with_completed_jobs(self, service, mock_completed_job):
        """Test listing results from completed jobs."""
        with patch.object(service.jobs_service, 'list_jobs') as mock_list_jobs:
            with patch('os.path.exists', return_value=True):
                with patch.object(service, 'get_result_metadata') as mock_metadata:
                    mock_list_jobs.return_value = [mock_completed_job]
                    mock_metadata.return_value = {"file_size": 1024, "format": "tif"}
                    
                    results = await service.list_results()
                    
                    assert len(results) == 2  # Two output types
                    assert all(isinstance(r, ResultItem) for r in results)
                    assert results[0].job_id == "job_123"
                    assert results[0].name == "test_indicator_result_geotiff"
                    assert results[0].type == "geotiff"
                    assert results[1].type == "json"

    @pytest.mark.asyncio
    async def test_list_results_filters_missing_files(self, service, mock_completed_job):
        """Test that missing output files are filtered out."""
        with patch.object(service.jobs_service, 'list_jobs') as mock_list_jobs:
            with patch('os.path.exists') as mock_exists:
                mock_list_jobs.return_value = [mock_completed_job]
                # Only one file exists
                mock_exists.side_effect = lambda path: path.endswith('.tif')
                
                with patch.object(service, 'get_result_metadata', return_value={}):
                    results = await service.list_results()
                    
                    assert len(results) == 1  # Only the existing file
                    assert results[0].type == "geotiff"

    @pytest.mark.asyncio
    async def test_list_results_handles_errors_gracefully(self, service):
        """Test that errors are handled gracefully."""
        with patch.object(service.jobs_service, 'list_jobs', side_effect=Exception("DB error")):
            results = await service.list_results()
            assert results == []

    @pytest.mark.asyncio
    async def test_get_job_results_success(self, service, mock_completed_job):
        """Test getting results for a specific job."""
        with patch.object(service.jobs_service, 'get_job') as mock_get_job:
            with patch('os.path.exists', return_value=True):
                with patch.object(service, 'get_result_metadata', return_value={"file_size": 2048}):
                    mock_get_job.return_value = mock_completed_job
                    
                    results = await service.get_job_results("job_123")
                    
                    assert len(results) == 2
                    assert all(r.job_id == "job_123" for r in results)

    @pytest.mark.asyncio
    async def test_get_job_results_no_outputs(self, service):
        """Test getting results for job with no outputs."""
        now = datetime.now(timezone.utc)
        # Create a simple mock object instead of JobResponse
        mock_job = MagicMock()
        mock_job.id = "job_123"
        mock_job.indicator_id = "test_indicator"
        mock_job.status = "completed"
        mock_job.progress = 1.0
        mock_job.outputs = {}
        mock_job.created_at = now
        
        with patch.object(service.jobs_service, 'get_job', return_value=mock_job):
            results = await service.get_job_results("job_123")
            assert results == []

    @pytest.mark.asyncio
    async def test_get_job_results_handles_errors(self, service):
        """Test error handling in get_job_results."""
        with patch.object(service.jobs_service, 'get_job', side_effect=Exception("Job not found")):
            results = await service.get_job_results("job_123")
            assert results == []

    @pytest.mark.asyncio
    async def test_get_result_metadata_file_exists(self, service):
        """Test getting metadata for existing file."""
        with patch('pathlib.Path.exists', return_value=True):
            with patch('pathlib.Path.stat') as mock_stat:
                mock_stat.return_value.st_size = 1024
                mock_stat.return_value.st_ctime = 1234567890
                
                metadata = await service.get_result_metadata("/test/result.tif")
                
                assert metadata["file_size"] == 1024
                assert metadata["format"] == "tif"
                assert metadata["created"] == 1234567890

    @pytest.mark.asyncio
    async def test_get_result_metadata_json_file(self, service):
        """Test getting metadata for JSON file with embedded metadata."""
        json_data = {
            "data": "test",
            "metadata": {
                "additional_info": "test_value",
                "processing_time": 123
            }
        }
        
        with patch('pathlib.Path.exists', return_value=True):
            with patch('pathlib.Path.stat') as mock_stat:
                with patch('builtins.open', mock_open(read_data=json.dumps(json_data))):
                    mock_stat.return_value.st_size = 512
                    mock_stat.return_value.st_ctime = 1234567890
                    
                    metadata = await service.get_result_metadata("/test/result.json")
                    
                    assert metadata["file_size"] == 512
                    assert metadata["format"] == "json"
                    assert metadata["additional_info"] == "test_value"
                    assert metadata["processing_time"] == 123

    @pytest.mark.asyncio
    async def test_get_result_metadata_file_not_exists(self, service):
        """Test getting metadata for non-existent file."""
        with patch('pathlib.Path.exists', return_value=False):
            metadata = await service.get_result_metadata("/test/nonexistent.tif")
            
            assert metadata["file_size"] == 0
            assert metadata["format"] == "unknown"
            assert metadata["created"] is None

    @pytest.mark.asyncio
    async def test_get_result_metadata_handles_json_errors(self, service):
        """Test handling of JSON parsing errors."""
        with patch('pathlib.Path.exists', return_value=True):
            with patch('pathlib.Path.stat') as mock_stat:
                with patch('builtins.open', mock_open(read_data="invalid json")):
                    mock_stat.return_value.st_size = 256
                    mock_stat.return_value.st_ctime = 1234567890
                    
                    metadata = await service.get_result_metadata("/test/invalid.json")
                    
                    # Should still return basic metadata
                    assert metadata["file_size"] == 256
                    assert metadata["format"] == "json"

    @pytest.mark.asyncio
    async def test_get_result_metadata_handles_stat_errors(self, service):
        """Test handling of file stat errors."""
        with patch('pathlib.Path.exists', return_value=True):
            with patch('pathlib.Path.stat', side_effect=OSError("Permission denied")):
                metadata = await service.get_result_metadata("/test/protected.tif")
                
                # Should return default metadata
                assert metadata["file_size"] == 0
                assert metadata["format"] == "unknown"

    @pytest.mark.asyncio
    async def test_service_initializes_jobs_service(self):
        """Test that ResultsService initializes JobsService correctly."""
        service = ResultsService()
        from ghsci.api.services.jobs_service import JobsService
        assert isinstance(service.jobs_service, JobsService)

    @pytest.fixture
    def results_service(self):
        # Patch JobsService inside ResultsService for isolation
        with patch("ghsci.api.services.results_service.JobsService") as MockJobsService:
            mock_jobs_service = MockJobsService.return_value
            service = ResultsService()
            service.jobs_service = mock_jobs_service
            yield service, mock_jobs_service

    @pytest.mark.asyncio
    async def test_list_results_empty(self, results_service):
        service, mock_jobs_service = results_service
        mock_jobs_service.list_jobs = AsyncMock(return_value=[])
        results = await service.list_results()
        assert results == []

    @pytest.mark.asyncio
    async def test_list_results_with_completed_job(self, results_service):
        service, mock_jobs_service = results_service
        job = MagicMock()
        job.status = "completed"
        job.outputs = {"geotiff": "/tmp/result.tif"}
        job.id = "job1"
        job.indicator_id = "ind1"
        mock_jobs_service.list_jobs = AsyncMock(return_value=[job])
        with patch("os.path.exists", return_value=True), \
             patch("ghsci.api.services.results_service.ResultsService.get_result_metadata", AsyncMock(return_value={"file_size": 123, "format": "tif"})):
            results = await service.list_results()
            assert len(results) == 1
            assert isinstance(results[0], ResultItem)
            assert results[0].job_id == "job1"
            assert results[0].ext == "tif"
            assert results[0].type == "geotiff"
            assert results[0].metadata["file_size"] == 123

    @pytest.mark.asyncio
    async def test_get_job_results_not_found(self, results_service):
        service, mock_jobs_service = results_service
        mock_jobs_service.get_job = AsyncMock(return_value=None)
        results = await service.get_job_results("jobX")
        assert results == []

    @pytest.mark.asyncio
    async def test_get_job_results_completed(self, results_service):
        service, mock_jobs_service = results_service
        job = MagicMock()
        job.status = "completed"
        job.outputs = {"json": "/tmp/result.json"}
        job.id = "job2"
        job.indicator_id = "ind2"
        mock_jobs_service.get_job = AsyncMock(return_value=job)
        with patch("os.path.exists", return_value=True), \
             patch("ghsci.api.services.results_service.ResultsService.get_result_metadata", AsyncMock(return_value={"file_size": 456, "format": "json"})):
            results = await service.get_job_results("job2")
            assert len(results) == 1
            assert results[0].job_id == "job2"
            assert results[0].ext == "json"
            assert results[0].type == "json"
            assert results[0].metadata["file_size"] == 456

    @pytest.mark.asyncio
    async def test_get_result_metadata_json(self, tmp_path, results_service):
        service, _ = results_service
        json_file = tmp_path / "result.json"
        json_file.write_text('{"metadata": {"foo": "bar"}}')
        meta = await service.get_result_metadata(str(json_file))
        assert meta["format"] == "json"
        assert meta["foo"] == "bar"
