import uuid
from datetime import datetime, timezone
from ghsci.api.models import JobLog
from ghsci.settings import settings
from ghsci.spatial.storage.backends import DuckDBBackend
from ghsci.api.services.jobs_event_bus import job_event_bus
from ghsci.api.models import JobEvent
import asyncio

class JobLogStore:
    def __init__(self):
        self.backend = DuckDBBackend({
            'db_url': str(settings.core.db_jobs_url),
            'connection_name': 'jobs',
            'schema': 'main',
        })
        self.table = 'job_logs'

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def close(self):
        try:
            conn = self.backend.connection
            if hasattr(conn, 'close'):
                conn.close()
        except Exception:
            pass

    async def create_log_entry(self, job_id: str, log_path: str) -> JobLog:
        log_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        sql = f"""
        INSERT INTO {self.table} (id, job_id, log_path, created_at)
        VALUES (?, ?, ?, ?)
        """
        self.backend.connection.execute(sql, [log_id, job_id, log_path, now])
        return JobLog(id=log_id, job_id=job_id, log_path=log_path, created_at=now)

    async def get_log_by_job_id(self, job_id: str) -> JobLog:
        sql = f"SELECT * FROM {self.table} WHERE job_id = ?"
        cur = self.backend.connection.execute(sql, [job_id])
        row = cur.fetchone()
        if not row:
            return None
        return JobLog(id=row[0], job_id=row[1], log_path=row[2], created_at=row[3])

    async def delete_log_by_job_id(self, job_id: str):
        sql = f"DELETE FROM {self.table} WHERE job_id = ?"
        self.backend.connection.execute(sql, [job_id])

    async def write_log_line(self, job_id: str, log_line: str):
        log_entry = await self.get_log_by_job_id(job_id)
        if not log_entry:
            raise ValueError(f"No log entry for job {job_id}")
        with open(log_entry.log_path, "a") as f:
            f.write(log_line + "\n")
        await job_event_bus.publish(JobEvent(type="log", job_id=job_id, data={"line": log_line}))
