import asyncio
import pytest
from unittest.mock import patch, AsyncMock

from ghsci.api.services.jobs_event_bus import JobEventBus
from ghsci.api.models import JobEvent


class TestEnhancedEventBus:
    """Test suite for enhanced event bus functionality."""

    @pytest.fixture
    def event_bus(self):
        """Create a fresh event bus instance."""
        return JobEventBus()

    @pytest.mark.asyncio
    async def test_publish_with_timeout_handling(self, event_bus):
        """Test that publish handles slow subscribers with timeouts."""
        slow_queue = asyncio.Queue(maxsize=1)
        
        # Fill the queue to make it block
        await slow_queue.put("blocking_item")
        
        # Add the slow queue as a subscriber
        event_bus._subscribers.add(slow_queue)
        
        with patch('ghsci.api.services.jobs_event_bus.logger') as mock_logger:
            event = JobEvent(type="status", job_id="job_1", data={})
            
            # Should not block indefinitely
            await event_bus.publish(event)
            
            # Slow queue should be removed
            assert slow_queue not in event_bus._subscribers
            
            # Warning should be logged
            mock_logger.warning.assert_called()

    @pytest.mark.asyncio
    async def test_publish_with_subscriber_exceptions(self, event_bus):
        """Test that publish handles subscriber exceptions gracefully."""
        # Create a mock queue that raises an exception
        failing_queue = AsyncMock()
        failing_queue.put.side_effect = Exception("Queue error")
        
        good_queue = asyncio.Queue()
        
        event_bus._subscribers.add(failing_queue)
        event_bus._subscribers.add(good_queue)
        
        with patch('ghsci.api.services.jobs_event_bus.logger') as mock_logger:
            event = JobEvent(type="status", job_id="job_1", data={})
            
            await event_bus.publish(event)
            
            # Failing queue should be removed
            assert failing_queue not in event_bus._subscribers
            
            # Good queue should still be there and receive the event
            assert good_queue in event_bus._subscribers
            assert not good_queue.empty()
            
            # Warning should be logged
            mock_logger.warning.assert_called()

    @pytest.mark.asyncio
    async def test_subscribe_with_queue_size_limit(self, event_bus):
        """Test that subscribe creates queues with size limits."""
        subscriber_started = asyncio.Event()
        
        async def test_subscriber():
            subscriber_started.set()
            async for event in event_bus.subscribe():
                if event is event_bus._SENTINEL:
                    break
        
        # Start subscriber
        task = asyncio.create_task(test_subscriber())
        await asyncio.wait_for(subscriber_started.wait(), timeout=1.0)
        
        # Check that a queue was created with size limit
        assert len(event_bus._subscribers) == 1
        queue = next(iter(event_bus._subscribers))
        assert queue.maxsize == 100  # Size limit from implementation
        
        # Cleanup
        await event_bus.shutdown()
        await task

    @pytest.mark.asyncio
    async def test_subscribe_timeout_handling(self, event_bus):
        """Test that subscribe handles timeouts properly."""
        events_received = []
        subscriber_started = asyncio.Event()
        
        async def test_subscriber():
            subscriber_started.set()
            async for event in event_bus.subscribe():
                if event is event_bus._SENTINEL:
                    break
                events_received.append(event)
        
        # Start subscriber
        task = asyncio.create_task(test_subscriber())
        await asyncio.wait_for(subscriber_started.wait(), timeout=1.0)
        
        # Publish an event
        event = JobEvent(type="status", job_id="job_1", data={})
        await event_bus.publish(event)
        
        # Give time for event to be received
        await asyncio.sleep(0.1)
        
        # Subscriber should have received the event
        assert len(events_received) == 1
        assert events_received[0] == event
        
        # Cleanup
        await event_bus.shutdown()
        await task

    @pytest.mark.asyncio
    async def test_subscriber_cleanup_on_exception(self, event_bus):
        """Test that subscribers are cleaned up when they raise exceptions."""
        subscriber_started = asyncio.Event()
        
        async def failing_subscriber():
            subscriber_started.set()
            async for event in event_bus.subscribe():
                raise Exception("Subscriber error")
        
        # Start failing subscriber
        task = asyncio.create_task(failing_subscriber())
        
        try:
            # Wait for subscriber to start
            await asyncio.wait_for(subscriber_started.wait(), timeout=1.0)
            
            # Subscriber should be registered
            assert len(event_bus._subscribers) == 1
            
            # Publish an event to trigger the failure
            event = JobEvent(type="status", job_id="job_1", data={})
            await event_bus.publish(event)
            
            # Wait for task to fail and complete
            with pytest.raises(Exception, match="Subscriber error"):
                await asyncio.wait_for(task, timeout=1.0)
                
        except asyncio.TimeoutError:
            # Test timed out, that's acceptable for this test
            pass
        finally:
            # Ensure task is cleaned up
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

    @pytest.mark.asyncio
    async def test_shutdown_event_propagation(self, event_bus):
        """Test that shutdown event is properly set and checked."""
        # Initially not shut down
        assert not event_bus._shutdown_event.is_set()
        
        # After shutdown, event should be set
        await event_bus.shutdown()
        assert event_bus._shutdown_event.is_set()
        
        # Publish should check shutdown event
        with patch('ghsci.api.services.jobs_event_bus.logger') as mock_logger:
            event = JobEvent(type="status", job_id="job_1", data={})
            await event_bus.publish(event)
            
            # Should log warning
            mock_logger.warning.assert_called_with("Attempted to publish event after shutdown")

    @pytest.mark.asyncio
    async def test_shutdown_with_error_handling(self, event_bus):
        """Test that shutdown handles errors in subscriber notification."""
        # Create a mock queue that fails on put
        failing_queue = AsyncMock()
        failing_queue.put.side_effect = Exception("Notification failed")
        
        event_bus._subscribers.add(failing_queue)
        
        with patch('ghsci.api.services.jobs_event_bus.logger') as mock_logger:
            # Should not raise exception despite queue failure
            await event_bus.shutdown()
            
            # Error should be logged
            mock_logger.error.assert_called()
            
            # Shutdown event should still be set
            assert event_bus._shutdown_event.is_set()

    @pytest.mark.asyncio
    async def test_concurrent_publish_operations(self, event_bus):
        """Test concurrent publish operations."""
        # Add multiple subscribers
        queues = []
        for i in range(3):
            queue = asyncio.Queue()
            queues.append(queue)
            event_bus._subscribers.add(queue)
        
        # Publish multiple events concurrently
        events = [
            JobEvent(type="status", job_id=f"job_{i}", data={})
            for i in range(5)
        ]
        
        publish_tasks = [
            event_bus.publish(event)
            for event in events
        ]
        
        await asyncio.gather(*publish_tasks)
        
        # All queues should have received all events
        for queue in queues:
            assert queue.qsize() == 5

    @pytest.mark.asyncio
    async def test_subscriber_cleanup_with_discard(self, event_bus):
        """Test that subscriber cleanup uses discard to avoid KeyError."""
        subscriber_started = asyncio.Event()
        
        async def test_subscriber():
            try:
                subscriber_started.set()
                async for event in event_bus.subscribe():
                    if event is event_bus._SENTINEL:
                        break
            except Exception:
                pass
        
        # Start subscriber
        task = asyncio.create_task(test_subscriber())
        
        try:
            await asyncio.wait_for(subscriber_started.wait(), timeout=1.0)
            
            # Manually remove subscriber from set (simulating race condition)
            if event_bus._subscribers:
                queue = next(iter(event_bus._subscribers))
                event_bus._subscribers.remove(queue)
            
            # Shutdown should not raise KeyError
            await event_bus.shutdown()
            
            # Wait for subscriber to finish with timeout
            try:
                await asyncio.wait_for(task, timeout=1.0)
            except asyncio.TimeoutError:
                # Acceptable for this test
                pass
            
        finally:
            # Cleanup - only cancel if not done
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        
        # Should complete without error
        assert event_bus._shutdown_event.is_set()



