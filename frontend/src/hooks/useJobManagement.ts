// Task management hook for clearing task lists and other task-related operations
import { useQueryClient } from '@tanstack/react-query';
import { useCallback } from 'react';
import { cancelJobApiV1JobsJobIdDelete, getListJobsApiV1JobsGetQueryKey, type JobResponse } from '../generated/api';
import { TaskService } from '../services/TaskService';

export const useJobManagement = () => {
  const queryClient = useQueryClient();

  const clearJobList = useCallback(async () => {
    try {
      // Get current tasks from cache to delete them
      const currentJobs = (queryClient.getQueryData(getListJobsApiV1JobsGetQueryKey()) as JobResponse[]) || [];

      if (currentJobs.length === 0) {
        console.log('No tasks to clear');
        return true;
      }

      // Delete all tasks one by one using the generated API function
      const deletePromises = currentJobs.map(async (job: JobResponse) => {
        try {
          await cancelJobApiV1JobsJobIdDelete(job.id);
          console.log(`Deleted task ${job.id}`);
          return { success: true, jobId: job.id };
        } catch (error) {
          console.error(`Failed to delete task ${job.id}:`, error);
          return { success: false, jobId: job.id, error };
        }
      });

      // Wait for all deletions to complete
      const results = await Promise.allSettled(deletePromises);

      // Count successes and failures
      let successCount = 0;
      let failureCount = 0;

      results.forEach((result: PromiseSettledResult<{ success: boolean; jobId: string; error?: unknown }>) => {
        if (result.status === 'fulfilled') {
          if (result.value.success) {
            successCount++;
          } else {
            failureCount++;
          }
        } else {
          failureCount++;
        }
      });

      console.log(`Task clearing completed: ${successCount} deleted, ${failureCount} failed`);

      // Invalidate the React Query cache for tasks to trigger a fresh fetch
      queryClient.invalidateQueries({
        queryKey: getListJobsApiV1JobsGetQueryKey()
      });

      return { successCount, failureCount };
    } catch (error) {
      console.error('Failed to clear task list:', error);
      throw error;
    }
  }, [queryClient]);

  return {
    clearJobList,
    // Temporary compatibility export to allow project switch integration to reset SSE
    resetOnProjectSwitch: TaskService.onProjectSwitch,
  };
};
