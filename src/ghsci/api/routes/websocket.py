"""WebSocket endpoints for real-time communication."""

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from typing import Dict, Set
import json
import asyncio
from ghsci.api.services.job_logs_store import JobLogStore
import os
from ghsci.api.services.jobs_event_bus import job_event_bus
from ghsci.api.models import JobEvent
from ghsci.settings import settings

router = APIRouter()

# Simple WebSocket connection manager
class ConnectionManager:
    def __init__(self):
        self.active_connections: Set[WebSocket] = set()

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.add(websocket)

    def disconnect(self, websocket: WebSocket):
        self.active_connections.remove(websocket)

    async def send_personal_message(self, message: str, websocket: WebSocket):
        await websocket.send_text(message)

    async def broadcast(self, message: str):
        for connection in self.active_connections:
            try:
                await connection.send_text(message)
            except:
                pass

manager = ConnectionManager()


@router.websocket("/jobs")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        # Wait for subscription message
        data = await websocket.receive_text()
        msg = json.loads(data)
        job_id_filter = msg.get("job_id")
        
        # Log subscription type
        if job_id_filter == "all":
            print(f"WebSocket subscribed to ALL jobs")
        else:
            print(f"WebSocket subscribed to specific job: {job_id_filter}")
            
        await websocket.send_text(json.dumps({"type": "subscribed", "job_id": job_id_filter}))
        event_gen = job_event_bus.subscribe()
        heartbeat_interval = settings.core.heartbeat_interval
        while True:
            try:
                event = await asyncio.wait_for(event_gen.__anext__(), timeout=heartbeat_interval)
                if job_id_filter == "all" or event.job_id == job_id_filter:
                    await websocket.send_text(event.model_dump_json())
            except asyncio.TimeoutError:
                await websocket.send_text(json.dumps({"type": "ping"}))
            except StopAsyncIteration:
                break  # Graceful close if event bus is closed
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:
        manager.disconnect(websocket)
        raise

async def stream_job_log(websocket: WebSocket, job_id: str):
    """Tail the job log file and send new lines to the client."""
    with JobLogStore() as log_store:
        log_entry = log_store.get_log_by_job_id(job_id)
        if not log_entry or not os.path.exists(log_entry.log_path):
            await websocket.send_text(json.dumps({"error": f"Log file not found for job {job_id}"}))
            return
        try:
            with open(log_entry.log_path, "r") as f:
                # Seek to end of file
                f.seek(0, os.SEEK_END)
                while True:
                    line = f.readline()
                    if line:
                        await websocket.send_text(json.dumps({"log": line.rstrip()}))
                    else:
                        await asyncio.sleep(0.5)
        except Exception as e:
            await websocket.send_text(json.dumps({"error": f"Error reading log: {e}"}))
