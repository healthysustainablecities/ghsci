import { useCallback, useMemo, useRef, useState } from 'react';
import type { Task } from '../adapters/tasks';
import { mapJobToTask } from '../adapters/tasks';
import { TaskService } from '../services/TaskService';

export function useTasksManagement(projectId: string | null) {
  const [tasks, setTasks] = useState<Task[]>([]);
  const startingRef = useRef(false);

  const startTask = useCallback(async (indicatorId: string, payload: any) => {
    if (startingRef.current) return;
    startingRef.current = true;
    try {
      const res = await TaskService.startTask(indicatorId, payload);
      if (res?.jobId) {
        const now = new Date().toISOString();
        setTasks(prev => [{ id: res.jobId!, status: 'queued', createdAt: now, modifiedAt: now } as Task, ...prev]);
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
    const jobs = await TaskService.listJobs();
    setTasks(jobs.map(mapJobToTask));
  }, [projectId]);

  const resetOnProjectSwitch = useCallback(() => {
    setTasks([]);
    TaskService.onProjectSwitch();
  }, []);

  return useMemo(() => ({ tasks, startTask, cancelTask, refreshTasks, resetOnProjectSwitch }), [tasks, startTask, cancelTask, refreshTasks, resetOnProjectSwitch]);
}
