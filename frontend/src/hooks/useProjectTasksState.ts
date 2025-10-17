import { useCallback, useRef, useState } from 'react';
import type { Task } from '../adapters/tasks';

export function useProjectTasksState() {
  const [tasksByProject, setTasksByProject] = useState<Record<string, Task[]>>({});
  const currentProjectRef = useRef<string | null>(null);

  const setCurrentProject = useCallback((projectId: string | null) => {
    currentProjectRef.current = projectId;
  }, []);

  const getTasks = useCallback((projectId: string | null): Task[] => {
    if (!projectId) return [];
    return tasksByProject[projectId] || [];
  }, [tasksByProject]);

  const upsertTasks = useCallback((projectId: string | null, updater: (prev: Task[]) => Task[]) => {
    if (!projectId) return;
    setTasksByProject(prev => ({ ...prev, [projectId]: updater(prev[projectId] || []) }));
  }, []);

  const resetTasksForProject = useCallback((projectId: string | null) => {
    if (!projectId) return;
    setTasksByProject(prev => {
      const copy = { ...prev };
      copy[projectId] = [];
      return copy;
    });
  }, []);

  return { setCurrentProject, getTasks, upsertTasks, resetTasksForProject } as const;
}
