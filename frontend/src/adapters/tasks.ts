import type { JobResponse } from '../generated/api';

export type TaskStatus = 'queued' | 'pending' | 'running' | 'completed' | 'failed';

export interface Task {
  id: string;
  status: TaskStatus;
  progress?: number | null;
  startedAt?: string | null;
  finishedAt?: string | null;
  createdAt?: string | null;
  modifiedAt?: string | null;
  message?: string | null;
  error?: string | null;
  indicatorId?: string | null;
  outputs?: Record<string, unknown>;
}

export function mapJobToTask(job: JobResponse): Task {
  return {
    id: job.id,
    status: (job.status as TaskStatus) || 'queued',
    progress: (job as any).progress ?? null,
    startedAt: (job as any).startedAt ?? null,
    finishedAt: (job as any).finishedAt ?? null,
    createdAt: (job as any).createdAt ?? null,
    modifiedAt: (job as any).modifiedAt ?? null,
    message: (job as any).message ?? null,
    error: (job as any).error ?? null,
    indicatorId: (job as any).indicator_id ?? null,
    outputs: (job as any).outputs ?? {},
  };
}

export function mapJobsToTasks(jobs: JobResponse[]): Task[] {
  return jobs.map(mapJobToTask);
}
