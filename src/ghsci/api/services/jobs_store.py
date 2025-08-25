import json
from typing import List, Optional
from ghsci.api.models import JobResponse
from ghsci.settings import settings
from ghsci.spatial.storage.backends import DuckDBBackend, DataNotFoundError
from datetime import datetime
from ghsci.api.services.jobs_event_bus import job_event_bus
from ghsci.api.models import JobEvent

class JobStore:
    def __init__(self):
        self.backend = DuckDBBackend({
            'db_url': str(settings.core.db_jobs_url),
            'connection_name': 'jobs',
            'schema': 'main',
        })
        self.table = 'jobs'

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

    async def create_job(self, job: JobResponse) -> JobResponse:
        existing_job = await self.get_job_by_param_hash(job.param_hash)
        if existing_job:
            return existing_job
        sql = f"""
        INSERT INTO {self.table} (
            id, param_hash, status, created_at, started_at, finished_at, error, notes, outputs, progress, modified_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        self.backend.connection.execute(sql, [
            job.id,
            job.param_hash,
            job.status,
            job.createdAt,
            job.startedAt,
            job.finishedAt,
            job.error,
            json.dumps(job.notes),
            json.dumps(job.outputs),
            job.progress,
            job.modifiedAt,
        ])
        await job_event_bus.publish(JobEvent(type="status", job_id=job.id, data={"status": job.status}))
        if job.progress is not None:
            await job_event_bus.publish(JobEvent(type="progress", job_id=job.id, data={"progress": job.progress}))
        return job

    async def update_job(self, job: JobResponse):
        sql = f"""
        UPDATE {self.table} SET
            status=?, started_at=?, finished_at=?, error=?, notes=?, outputs=?, progress=?, modified_at=?
        WHERE id=?
        """
        self.backend.connection.execute(sql, [
            job.status,
            job.startedAt,
            job.finishedAt,
            job.error,
            json.dumps(job.notes),
            json.dumps(job.outputs),
            job.progress,
            job.modifiedAt,
            job.id,
        ])
        await job_event_bus.publish(JobEvent(type="status", job_id=job.id, data={"status": job.status}))
        if job.progress is not None:
            await job_event_bus.publish(JobEvent(type="progress", job_id=job.id, data={"progress": job.progress}))

    async def get_job(self, job_id: str) -> Optional[JobResponse]:
        sql = f"SELECT * FROM {self.table} WHERE id = ?"
        cur = self.backend.connection.execute(sql, [job_id])
        row = cur.fetchone()
        if not row:
            return None
        return self._row_to_job(row)

    async def get_job_by_param_hash(self, param_hash: str) -> Optional[JobResponse]:
        sql = f"SELECT * FROM {self.table} WHERE param_hash = ?"
        cur = self.backend.connection.execute(sql, [param_hash])
        row = cur.fetchone()
        if not row:
            return None
        return self._row_to_job(row)

    async def list_jobs(self) -> List[JobResponse]:
        sql = f"SELECT * FROM {self.table} ORDER BY created_at DESC"
        cur = self.backend.connection.execute(sql)
        return [self._row_to_job(row) for row in cur.fetchall()]

    async def delete_job(self, job_id: str):
        sql = f"DELETE FROM {self.table} WHERE id = ?"
        self.backend.connection.execute(sql, [job_id])

    def _row_to_job(self, row) -> JobResponse:
        return JobResponse(
            id=row[0],
            param_hash=row[1],
            status=row[2],
            createdAt=row[3],
            startedAt=row[4],
            finishedAt=row[5],
            error=row[6],
            notes=json.loads(row[7]) if row[7] else [],
            outputs=json.loads(row[8]) if row[8] else {},
            progress=row[9],
            modifiedAt=row[10],
        )
