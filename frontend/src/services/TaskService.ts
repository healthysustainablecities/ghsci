import { cancelJobApiV1JobsJobIdDelete, listJobsApiV1JobsGet, runIndicatorApiV1IndicatorsIndicatorIdRunPost, type JobResponse, type RunIndicatorRequest } from '../generated/api';
import { sseClient } from '../lib/sseClient';
import { isCancelJobResponse, isRunIndicatorResponse, type RunIndicatorResponse } from '../types/api';
import { Logger } from '../utils/logger';

export class TaskService {
  private static currentAbortControllers = new Set<AbortController>();
  private static hasActiveTask = false;

  static abortAllInFlight(): void {
    for (const c of Array.from(TaskService.currentAbortControllers)) {
      try {
        c.abort();
      } catch (error) {
        // Silently handle abort errors
        Logger.warn('Error aborting controller', 'TaskService.abortAllInFlight', { error });
      }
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

  static async listTasks(): Promise<JobResponse[]> {
    const c = new AbortController();
    TaskService.currentAbortControllers.add(c);
    try {
      const res = await listJobsApiV1JobsGet(c.signal);
      return res || [];
    } catch (error) {
      Logger.error('Failed to list tasks', 'TaskService.listTasks', { error });
      throw error;
    } finally {
      TaskService.currentAbortControllers.delete(c);
    }
  }

  static async startTask(indicatorId: string, data: RunIndicatorRequest): Promise<RunIndicatorResponse> {
    const c = new AbortController();
    TaskService.currentAbortControllers.add(c);
    try {
      const res = await runIndicatorApiV1IndicatorsIndicatorIdRunPost(indicatorId, data, undefined, c.signal);

      // Validate response structure
      if (!isRunIndicatorResponse(res)) {
        throw new Error('Invalid response format from indicator run');
      }

      // Only set active if we have a jobId
      if (res.jobId) {
        TaskService.hasActiveTask = true;
        TaskService.ensureSSEConnected();
      }

      return res;
    } finally {
      TaskService.currentAbortControllers.delete(c);
    }
  }

  static async cancelTask(taskId: string): Promise<void> {
    const c = new AbortController();
    TaskService.currentAbortControllers.add(c);
    try {
      const res = await cancelJobApiV1JobsJobIdDelete(taskId, undefined, c.signal);

      // Validate response if it's not void
      if (res !== undefined && !isCancelJobResponse(res)) {
        Logger.warn('Unexpected response format from task cancellation', 'TaskService.cancelTask', { taskId, response: res });
      }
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
