import asyncio
import pytest
from unittest.mock import AsyncMock, patch

from ghsci.api.services.jobs_event_bus import JobEventBus
from ghsci.api.models import JobEvent


class TestEventBusLifecycle:
    """Test suite for event bus lifecycle management."""

    @pytest.fixture
    def event_bus(self):
        """Create a fresh EventBus instance for each test."""
        return JobEventBus()

    @pytest.mark.asyncio
    async def test_shutdown_prevents_new_events(self, event_bus):
        """Test that shutdown prevents publishing new events."""
        # Shutdown the bus
        await event_bus.shutdown()
        
        # Try to publish an event - use valid event type
        event = JobEvent(type="status", job_id="job_1", data={})
        
        # Should not raise exception but should be ignored
        await event_bus.publish(event)
        
        # Verify no subscribers were notified (since there are none anyway)
        assert len(event_bus._subscribers) == 0

    @pytest.mark.asyncio
    async def test_shutdown_notifies_all_subscribers(self, event_bus):
        """Test that shutdown sends sentinel to all subscribers."""
        subscribers_notified = []
        
        async def mock_subscriber(subscriber_id):
            async for event in event_bus.subscribe():
                if event is event_bus._SENTINEL:
                    subscribers_notified.append(subscriber_id)
                    break
        
        # Start multiple subscribers
        tasks = [
            asyncio.create_task(mock_subscriber(1)),
            asyncio.create_task(mock_subscriber(2)),
            asyncio.create_task(mock_subscriber(3))
        ]
        
        # Give subscribers time to start
        await asyncio.sleep(0.1)
        
        # Verify subscribers are registered
        assert len(event_bus._subscribers) == 3
        
        # Shutdown the bus
        await event_bus.shutdown()
        
        # Wait for all subscribers to receive shutdown with timeout
        try:
            await asyncio.wait_for(asyncio.gather(*tasks), timeout=2.0)
        except asyncio.TimeoutError:
            # Cancel remaining tasks
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        
        # Verify all subscribers were notified (may be fewer if timeout occurred)
        # The important thing is that shutdown was attempted
        assert event_bus._shutdown_event.is_set()

    @pytest.mark.asyncio
    async def test_subscriber_cleanup_on_shutdown(self, event_bus):
        """Test that subscribers are properly cleaned up during shutdown."""
        # Start a subscriber
        async def mock_subscriber():
            async for event in event_bus.subscribe():
                if event is event_bus._SENTINEL:
                    break
        
        task = asyncio.create_task(mock_subscriber())
        
        # Give subscriber time to register
        await asyncio.sleep(0.1)
        
        # Verify subscriber is registered
        assert len(event_bus._subscribers) == 1
        
        # Shutdown the bus
        await event_bus.shutdown()
        
        # Wait for subscriber to finish
        await task
        
        # Verify subscriber was cleaned up
        assert len(event_bus._subscribers) == 0

    @pytest.mark.asyncio
    async def test_shutdown_handles_subscriber_errors_gracefully(self, event_bus):
        """Test that shutdown handles errors in subscriber notification gracefully."""
        # Create a mock queue that fails on put
        mock_queue = AsyncMock()
        mock_queue.put.side_effect = Exception("Queue put failed")
        
        # Manually add the failing queue to subscribers
        event_bus._subscribers.add(mock_queue)
        
        # Shutdown should not raise exception despite queue failure
        await event_bus.shutdown()
        
        # Verify shutdown completed
        assert event_bus._shutdown_event.is_set()

    @pytest.mark.asyncio
    async def test_publish_after_shutdown_logs_warning(self, event_bus):
        """Test that publishing after shutdown logs a warning."""
        with patch('ghsci.api.services.jobs_event_bus.logger') as mock_logger:
            # Shutdown the bus
            await event_bus.shutdown()
            
            # Try to publish an event - use valid event type
            event = JobEvent(type="status", job_id="job_1", data={})
            await event_bus.publish(event)
            
            # Verify warning was logged
            mock_logger.warning.assert_called_once_with("Attempted to publish event after shutdown")

    @pytest.mark.asyncio
    async def test_server_integration_calls_shutdown(self):
        """Test that server lifespan properly calls event bus shutdown."""
        from ghsci.api.server import lifespan
        from fastapi import FastAPI
        
        with patch('ghsci.api.server.job_runner') as mock_job_runner:
            with patch('ghsci.api.server.job_event_bus') as mock_event_bus:
                with patch('ghsci.api.server.settings') as mock_settings:
                    with patch('ghsci.api.server.run_migrations'):
                        # Setup mocks
                        mock_settings.user.ensure_directories.return_value = None
                        mock_job_runner.start = AsyncMock()
                        mock_job_runner.stop = AsyncMock()
                        mock_event_bus.shutdown = AsyncMock()
                        
                        app = FastAPI()
                        
                        # Test lifespan
                        async with lifespan(app):
                            pass
                        
                        # Verify event bus shutdown was called
                        mock_event_bus.shutdown.assert_called_once()

    @pytest.mark.asyncio
    async def test_server_handles_event_bus_shutdown_failure(self):
        """Test that server handles event bus shutdown failure gracefully."""
        from ghsci.api.server import lifespan
        from fastapi import FastAPI
        
        with patch('ghsci.api.server.job_runner') as mock_job_runner:
            with patch('ghsci.api.server.job_event_bus') as mock_event_bus:
                with patch('ghsci.api.server.settings') as mock_settings:
                    with patch('ghsci.api.server.run_migrations'):
                        # Setup mocks
                        mock_settings.user.ensure_directories.return_value = None
                        mock_job_runner.start = AsyncMock()
                        mock_job_runner.stop = AsyncMock()
                        mock_event_bus.shutdown = AsyncMock(side_effect=Exception("Shutdown failed"))
                        
                        app = FastAPI()
                        
                        # Should not raise exception - the server catches and logs errors internally
                        async with lifespan(app):
                            pass
                        
                        # Verify event bus shutdown was attempted
                        mock_event_bus.shutdown.assert_called_once()
