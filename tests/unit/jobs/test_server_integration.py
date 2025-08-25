import asyncio
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from fastapi import FastAPI
from ghsci.api.server import lifespan


class TestServerIntegration:
    """Test suite for server integration with job runner."""

    @patch('ghsci.api.server.job_runner')
    @patch('ghsci.api.server.run_migrations')
    @patch('ghsci.api.server.settings')
    @pytest.mark.asyncio
    async def test_lifespan_starts_and_stops_job_runner(self, mock_settings, 
                                                       mock_migrations, mock_job_runner):
        """Test that lifespan properly starts and stops job runner."""
        # Setup mocks
        mock_settings.user.ensure_directories.return_value = None
        mock_settings.core.db_url = "sqlite:///test.db"
        mock_settings.core.db_jobs_url = "sqlite:///test_jobs.db"
        mock_settings.core.migrations_dir = "/test/migrations"
        
        mock_job_runner.start = AsyncMock()
        mock_job_runner.stop = AsyncMock()
        
        app = FastAPI()
        
        # Test lifespan context manager
        async with lifespan(app):
            # Verify start was called
            mock_job_runner.start.assert_called_once()
            
            # Verify directories and migrations
            mock_settings.user.ensure_directories.assert_called_once()
            assert mock_migrations.call_count == 2  # Two DB migrations
        
        # Verify stop was called after context exit
        mock_job_runner.stop.assert_called_once()

    @patch('ghsci.api.server.job_runner')
    @patch('ghsci.api.server.run_migrations')
    @patch('ghsci.api.server.settings')
    @pytest.mark.asyncio
    async def test_lifespan_handles_start_failure(self, mock_settings, 
                                                 mock_migrations, mock_job_runner):
        """Test that lifespan handles job runner start failure."""
        # Setup mocks
        mock_settings.user.ensure_directories.return_value = None
        mock_settings.core.db_url = "sqlite:///test.db"
        mock_settings.core.db_jobs_url = "sqlite:///test_jobs.db"
        mock_settings.core.migrations_dir = "/test/migrations"
        
        mock_job_runner.start = AsyncMock(side_effect=Exception("Start failed"))
        mock_job_runner.stop = AsyncMock()
        
        app = FastAPI()
        
        # Should raise the start exception
        with pytest.raises(Exception, match="Start failed"):
            async with lifespan(app):
                pass

    @patch('ghsci.api.server.job_runner')
    @patch('ghsci.api.server.run_migrations')
    @patch('ghsci.api.server.settings')
    @pytest.mark.asyncio
    async def test_lifespan_handles_stop_failure(self, mock_settings, 
                                                mock_migrations, mock_job_runner):
        """Test that lifespan handles job runner stop failure gracefully."""
        # Setup mocks
        mock_settings.user.ensure_directories.return_value = None
        mock_settings.core.db_url = "sqlite:///test.db"
        mock_settings.core.db_jobs_url = "sqlite:///test_jobs.db"
        mock_settings.core.migrations_dir = "/test/migrations"
        
        mock_job_runner.start = AsyncMock()
        mock_job_runner.stop = AsyncMock(side_effect=Exception("Stop failed"))
        
        app = FastAPI()
        
        # Should not raise exception even if stop fails
        async with lifespan(app):
            pass
        
        # Verify both start and stop were called
        mock_job_runner.start.assert_called_once()
        mock_job_runner.stop.assert_called_once()

    @patch('ghsci.api.server.job_runner')
    @patch('ghsci.api.server.run_migrations', side_effect=Exception("Migration failed"))
    @patch('ghsci.api.server.settings')
    @pytest.mark.asyncio
    async def test_lifespan_handles_migration_failure(self, mock_settings, 
                                                     mock_migrations, mock_job_runner):
        """Test that lifespan handles migration failure."""
        # Setup mocks
        mock_settings.user.ensure_directories.return_value = None
        mock_settings.core.db_url = "sqlite:///test.db"
        mock_settings.core.db_jobs_url = "sqlite:///test_jobs.db"
        mock_settings.core.migrations_dir = "/test/migrations"
        
        mock_job_runner.start = AsyncMock()
        mock_job_runner.stop = AsyncMock()
        
        app = FastAPI()
        
        # Should raise the migration exception
        with pytest.raises(Exception, match="Migration failed"):
            async with lifespan(app):
                pass
        
        # Job runner should not be started if migrations fail
        mock_job_runner.start.assert_not_called()

    @patch('ghsci.api.server.job_runner')
    @patch('ghsci.api.server.run_migrations')
    @patch('ghsci.api.server.settings')
    @pytest.mark.asyncio
    async def test_lifespan_startup_sequence(self, mock_settings, 
                                           mock_migrations, mock_job_runner):
        """Test that lifespan startup happens in correct order."""
        # Setup mocks
        mock_settings.user.ensure_directories.return_value = None
        mock_settings.core.db_url = "sqlite:///test.db"
        mock_settings.core.db_jobs_url = "sqlite:///test_jobs.db"
        mock_settings.core.migrations_dir = "/test/migrations"
        
        call_order = []
        
        def track_call(name):
            call_order.append(name)
        
        mock_settings.user.ensure_directories.side_effect = lambda: track_call("ensure_directories")
        mock_migrations.side_effect = lambda *args: track_call(f"migration_{args[0]}")
        mock_job_runner.start = AsyncMock(side_effect=lambda: track_call("job_runner_start"))
        mock_job_runner.stop = AsyncMock(side_effect=lambda: track_call("job_runner_stop"))
        
        app = FastAPI()
        
        async with lifespan(app):
            pass
        
        # Verify correct order: directories -> migrations -> job runner start -> job runner stop
        expected_order = [
            "ensure_directories",
            "migration_sqlite:///test.db",
            "migration_sqlite:///test_jobs.db", 
            "job_runner_start",
            "job_runner_stop"
        ]
        assert call_order == expected_order
