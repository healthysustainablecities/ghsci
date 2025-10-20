import { useCallback, useMemo, useRef, useState } from 'react';
import type { JobResponse } from '../generated/api';
import { TaskService } from '../services/TaskService';

export function useTasksManagement(projectId: string | null) {
  const [tasks, setTasks] = useState<JobResponse[]>([]);
  const startingRef = useRef(false);

  const startTask = useCallback(async (indicatorId: string, payload: any) => {
    if (startingRef.current) return;
    startingRef.current = true;
    try {
      const res = await TaskService.startTask(indicatorId, payload);
      if (res?.jobId) {
        const now = new Date().toISOString();
        const newTask: JobResponse = {
          id: res.jobId!,
          indicator_id: indicatorId,
          status: 'queued',
          progress: 0,
          createdAt: now,
          modifiedAt: now,
          startedAt: null,
          finishedAt: null,
          error: undefined,
          outputs: {},
        } as JobResponse;
        setTasks(prev => [newTask, ...prev]);
      }
    } finally {
      startingRef.current = false;
    }
  }, []);

  const cancelTask = useCallback(async (taskId: string) => {
    await TaskService.cancelTask(taskId);
  }, []);

  const refreshTasks = useCallback(async () => {
    // Per requirements, do not auto-load on project switch; only when explicitly called
    if (!projectId) return;
    const tasks = await TaskService.listTasks();
    setTasks(tasks);
  }, [projectId]);

  const resetOnProjectSwitch = useCallback(() => {
    setTasks([]);
    TaskService.onProjectSwitch();
  }, []);

  return useMemo(() => ({ tasks, startTask, cancelTask, refreshTasks, resetOnProjectSwitch }), [tasks, startTask, cancelTask, refreshTasks, resetOnProjectSwitch]);
}
