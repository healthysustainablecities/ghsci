import { cancelJobApiV1JobsJobIdDelete, listJobsApiV1JobsGet, runIndicatorApiV1IndicatorsIndicatorIdRunPost, type JobResponse, type RunIndicatorRequest } from '../generated/api';
import { sseClient } from '../lib/sseClient';

export class TaskService {
  private static currentAbortControllers = new Set<AbortController>();
  private static hasActiveTask = false;

  static abortAllInFlight(): void {
    for (const c of Array.from(TaskService.currentAbortControllers)) {
      try { c.abort(); } catch {}
      TaskService.currentAbortControllers.delete(c);
    }
  }

  static disconnectSSE(): void {
    sseClient.disconnect();
  }

  static ensureSSEConnected(): void {
    if (!sseClient.isConnected()) {
      void sseClient.connect();
    }
  }

  static async listJobs(): Promise<JobResponse[]> {
    const c = new AbortController();
    TaskService.currentAbortControllers.add(c);
    try {
      const res = await listJobsApiV1JobsGet(c.signal);
      return res;
    } finally {
      TaskService.currentAbortControllers.delete(c);
    }
  }

  static async startTask(indicatorId: string, data: RunIndicatorRequest): Promise<{ jobId?: string }> {
    const c = new AbortController();
    TaskService.currentAbortControllers.add(c);
    try {
      const res = await runIndicatorApiV1IndicatorsIndicatorIdRunPost(indicatorId, data, undefined, c.signal);
      if (res && (res as any).jobId) {
        TaskService.hasActiveTask = true;
        TaskService.ensureSSEConnected();
      }
      return res as any;
    } finally {
      TaskService.currentAbortControllers.delete(c);
    }
  }

  static async cancelTask(jobId: string): Promise<void> {
    const c = new AbortController();
    TaskService.currentAbortControllers.add(c);
    try {
      await cancelJobApiV1JobsJobIdDelete(jobId, undefined as any, c.signal as any);
    } finally {
      TaskService.currentAbortControllers.delete(c);
    }
  }

  static onProjectSwitch(): void {
    TaskService.abortAllInFlight();
    TaskService.hasActiveTask = false;
    TaskService.disconnectSSE();
  }
}
