import uuid
from datetime import datetime, timezone
from ghsci.api.models import JobLog
from ghsci.settings import settings
from ghsci.spatial.storage.connection_manager import configure_connection, execute, execute_write
from ghsci.api.services.jobs_event_bus import job_event_bus
from ghsci.api.models import JobEvent
from pathlib import Path

class JobLogStore:
    def __init__(self):
        # Configure the connection using the connection manager
        configure_connection(
            'jobs',
            db_url=str(settings.core.db_jobs_url),
            max_memory='2GB',
            threads=2,
            auto_load_spatial=True
        )
        self.table = 'job_logs'

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        # Connection is managed by the pool, no need to close here
        pass



    async def create_log_entry(self, job_id: str, log_path: str) -> JobLog:
        log_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        # Ensure plain string path for DuckDB parameter binding
        log_path_str = str(log_path)
        sql = f"""
        INSERT INTO {self.table} (id, job_id, log_path, created_at)
        VALUES (?, ?, ?, ?)
        """
        execute_write(sql, (log_id, job_id, log_path_str, now), name='jobs')
        return JobLog(id=log_id, job_id=job_id, log_path=log_path_str, created_at=now)

    async def get_log_by_job_id(self, job_id: str) -> JobLog:
        sql = f"SELECT * FROM {self.table} WHERE job_id = ?"
        cur = execute(sql, (job_id,), name='jobs')
        row = cur.fetchone()
        if not row:
            return None
        return self._row_to_job_log(row)

    async def delete_log_by_job_id(self, job_id: str):
        sql = f"DELETE FROM {self.table} WHERE job_id = ?"
        execute_write(sql, (job_id,), name='jobs')

    async def write_log_line(self, job_id: str, log_line: str):
        """Write a log line directly to the log file."""
        log_entry = await self.get_log_by_job_id(job_id)
        if not log_entry:
            # Log entry should already exist, created by the indicators route
            return
        
        # Write directly to the log file
        try:
            with open(log_entry.log_path, "a") as f:
                timestamp = datetime.now(timezone.utc).isoformat()
                f.write(f"[{timestamp}] {log_line}\n")
        except Exception as e:
            # Log the error but don't fail the job
            print(f"Failed to write log line for job {job_id}: {e}")
        
        # Always publish event immediately for real-time updates
        try:
            await job_event_bus.publish(JobEvent(type="log", job_id=job_id, data={"line": log_line}))
        except Exception as e:
            print(f"Failed to publish log event for job {job_id}: {e}")

    def _row_to_job_log(self, row) -> JobLog:
        """Convert database row to JobLog model."""
        # Assuming row is a tuple with columns in order: id, job_id, log_path, created_at
        return JobLog(
            id=row[0],
            job_id=row[1],
            log_path=row[2],
            created_at=row[3]
        )
