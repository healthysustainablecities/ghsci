import asyncio
import logging
from typing import Dict, Set, AsyncGenerator, Optional
from dataclasses import dataclass, field
from datetime import datetime, timezone
from collections import deque
from ghsci.api.models import JobEvent
import weakref

logger = logging.getLogger(__name__)

@dataclass
class EventSubscription:
    """Thread-safe subscription with proper state management"""
    id: str
    queue: asyncio.Queue
    job_filter: str
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    is_active: bool = True
    _last_event_id: int = 0
    
    @property
    def last_event_id(self) -> int:
        return self._last_event_id
    
    def update_last_event_id(self, event_id: int) -> None:
        """Thread-safe update of last event ID"""
        self._last_event_id = max(self._last_event_id, event_id)

class EventBus:
    """Production-ready event bus with proper concurrency and memory management"""
    
    def __init__(self, max_buffer_size: int = 1000, max_queue_size: int = 100):
        self._subscriptions: Dict[str, EventSubscription] = {}
        self._event_buffer: deque = deque(maxlen=max_buffer_size)  # Fixed-size buffer
        self._event_counter = 0
        self._lock = asyncio.Lock()
        self._shutdown_event = asyncio.Event()
        self._max_queue_size = max_queue_size
        self._cleanup_task: Optional[asyncio.Task] = None
        
        # Start cleanup task - will be initialized when first used
        self._cleanup_task = None
    
    def _ensure_cleanup_task(self) -> None:
        """Ensure cleanup task is running"""
        if self._cleanup_task is None and not self._shutdown_event.is_set():
            try:
                loop = asyncio.get_running_loop()
                self._cleanup_task = loop.create_task(self._periodic_cleanup())
            except RuntimeError:
                # No event loop running, will start when needed
                pass

    async def publish(self, event: JobEvent) -> None:
        """Publish event with proper error handling and backpressure"""
        if self._shutdown_event.is_set():
            logger.warning("Attempted to publish event after shutdown")
            return
            
        # Ensure cleanup task is running
        self._ensure_cleanup_task()
            
        try:
            async with self._lock:
                # Generate event ID and data
                self._event_counter += 1
                event_data = {
                    "id": self._event_counter,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "type": event.type,
                    "data": event.model_dump()
                }
                
                # Add to buffer (deque handles maxlen automatically)
                self._event_buffer.append(event_data)
                
                # Deliver to relevant subscribers only
                await self._deliver_to_subscribers(event_data)
                
        except Exception as e:
            logger.error(f"Failed to publish event: {e}")
            raise
    
    async def _deliver_to_subscribers(self, event_data: dict) -> None:
        """Deliver event only to relevant subscribers with backpressure handling"""
        failed_subscriptions = []
        
        for sub_id, subscription in list(self._subscriptions.items()):
            if not subscription.is_active:
                continue
                
            # Early filtering - skip if not relevant
            if (subscription.job_filter != "all" and 
                event_data["data"].get("job_id") != subscription.job_filter):
                continue
            
            try:
                # Handle backpressure intelligently
                if subscription.queue.full():
                    # Remove oldest event to make room
                    try:
                        subscription.queue.get_nowait()
                        logger.debug(f"Backpressure: dropped old event for {sub_id}")
                    except asyncio.QueueEmpty:
                        pass
                
                # Add new event
                subscription.queue.put_nowait(event_data)
                
            except Exception as e:
                logger.warning(f"Failed to deliver event to {sub_id}: {e}")
                failed_subscriptions.append(sub_id)
        
        # Clean up failed subscriptions
        for sub_id in failed_subscriptions:
            await self._remove_subscription(sub_id)
    
    async def subscribe(self, job_filter: str = "all", last_event_id: int = 0) -> AsyncGenerator[dict, None]:
        """Subscribe to events with proper cleanup and error handling"""
        subscription_id = f"sub_{id(self)}_{asyncio.current_task().get_name()}"
        queue = asyncio.Queue(maxsize=self._max_queue_size)
        
        subscription = EventSubscription(
            id=subscription_id,
            queue=queue,
            job_filter=job_filter
        )
        
        async with self._lock:
            self._subscriptions[subscription_id] = subscription
        
        try:
            # Send missed events first
            missed_events = await self._get_missed_events(last_event_id, job_filter)
            for event in missed_events:
                yield event
                subscription.update_last_event_id(event["id"])
            
            # Stream live events
            while not self._shutdown_event.is_set() and subscription.is_active:
                try:
                    # Wait for new events with timeout
                    event = await asyncio.wait_for(
                        subscription.queue.get(), 
                        timeout=30.0
                    )
                    
                    if event is None:  # Shutdown signal
                        break
                        
                    yield event
                    subscription.update_last_event_id(event["id"])
                    
                except asyncio.TimeoutError:
                    # Send heartbeat
                    yield {
                        "id": subscription.last_event_id,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "type": "heartbeat",
                        "data": {"message": "Connection alive"}
                    }
                    
        except Exception as e:
            logger.error(f"Error in subscription {subscription_id}: {e}")
            raise
        finally:
            await self._remove_subscription(subscription_id)
    
    async def _get_missed_events(self, last_event_id: int, job_filter: str) -> list:
        """Get missed events with proper filtering"""
        missed = []
        
        for event in self._event_buffer:
            if event["id"] > last_event_id:
                if job_filter == "all" or event["data"].get("job_id") == job_filter:
                    missed.append(event)
        
        return missed
    
    async def _remove_subscription(self, subscription_id: str) -> None:
        """Safely remove subscription with cleanup"""
        async with self._lock:
            subscription = self._subscriptions.pop(subscription_id, None)
            if subscription:
                subscription.is_active = False
                # Clear queue to free memory
                while not subscription.queue.empty():
                    try:
                        subscription.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
    
    async def _periodic_cleanup(self) -> None:
        """Periodic cleanup of dead subscriptions"""
        while not self._shutdown_event.is_set():
            try:
                await asyncio.sleep(60)  # Clean up every minute
                
                async with self._lock:
                    dead_subscriptions = [
                        sub_id for sub_id, sub in self._subscriptions.items()
                        if not sub.is_active
                    ]
                    
                    for sub_id in dead_subscriptions:
                        await self._remove_subscription(sub_id)
                        
                    if dead_subscriptions:
                        logger.debug(f"Cleaned up {len(dead_subscriptions)} dead subscriptions")
                        
            except Exception as e:
                logger.error(f"Error in periodic cleanup: {e}")
    
    async def shutdown(self) -> None:
        """Graceful shutdown with proper cleanup"""
        self._shutdown_event.set()
        
        # Cancel cleanup task
        if self._cleanup_task:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
        
        async with self._lock:
            # Signal all subscribers to stop
            for subscription in self._subscriptions.values():
                subscription.is_active = False
                try:
                    subscription.queue.put_nowait(None)
                except asyncio.QueueFull:
                    pass
        
        # Wait for cleanup
        while self._subscriptions:
            await asyncio.sleep(0.1)
    
    def get_stats(self) -> dict:
        """Get comprehensive statistics"""
        return {
            "active_subscriptions": len([s for s in self._subscriptions.values() if s.is_active]),
            "total_subscriptions": len(self._subscriptions),
            "buffer_size": len(self._event_buffer),
            "buffer_capacity": self._event_buffer.maxlen,
            "event_counter": self._event_counter,
            "shutdown_requested": self._shutdown_event.is_set()
        }

# Singleton instance
event_bus = EventBus()
