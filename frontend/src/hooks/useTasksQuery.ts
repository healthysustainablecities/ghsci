/**
 * Tasks Query Hook
 *
 * Centralized React Query hook for task management
 * to replace manual state management in TasksManager
 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback } from 'react';
import { TASK_CONFIG } from '../constants/app';
import { TaskService } from '../services/TaskService';
import { queryKeys } from '../utils/queryKeys';

export function useTasksQuery() {
  const queryClient = useQueryClient();

  // Main tasks query
  const tasksQuery = useQuery({
    queryKey: queryKeys.tasks.list({}),
    queryFn: () => TaskService.listTasks(),
    staleTime: 30000, // 30 seconds
    refetchInterval: TASK_CONFIG.POLLING_INTERVAL,
    refetchIntervalInBackground: false,
    retry: 3,
    retryDelay: (attemptIndex) => Math.min(1000 * 2 ** attemptIndex, 30000),
  });

  // Manual refetch function
  const refetchTasks = useCallback(async () => {
    return queryClient.invalidateQueries({ queryKey: queryKeys.tasks.all });
  }, [queryClient]);

  // Clear tasks function
  const clearTasks = useCallback(() => {
    queryClient.setQueryData(queryKeys.tasks.list({}), []);
  }, [queryClient]);

  // Get recent tasks (limited to MAX_DISPLAY_TASKS)
  const recentTasks = tasksQuery.data?.slice(0, TASK_CONFIG.MAX_DISPLAY_TASKS) || [];

  return {
    // Query state
    tasks: tasksQuery.data || [],
    recentTasks,
    isLoading: tasksQuery.isLoading,
    isFetching: tasksQuery.isFetching,
    error: tasksQuery.error,
    isError: tasksQuery.isError,

    // Actions
    refetch: tasksQuery.refetch,
    refetchTasks,
    clearTasks,

    // Query metadata
    isStale: tasksQuery.isStale,
    dataUpdatedAt: tasksQuery.dataUpdatedAt,
    errorUpdatedAt: tasksQuery.errorUpdatedAt,
  };
}
