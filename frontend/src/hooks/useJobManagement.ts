// Job management hook for clearing job lists and other job-related operations
import { useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import axios from 'axios';

export const useJobManagement = () => {
  const queryClient = useQueryClient();

  const clearJobList = useCallback(async () => {
    try {
      // Clear jobs via REST API - delete all jobs one by one
      const baseUrl = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1';
      
      // Get current jobs from cache to delete them
      const currentJobs = queryClient.getQueryData(['listJobsApiV1JobsGet'])?.data || [];
      
      if (currentJobs.length === 0) {
        console.log('No jobs to clear');
        return true;
      }

      // Delete all jobs one by one
      const deletePromises = currentJobs.map(async (job: any) => {
        try {
          await axios.delete(`${baseUrl}/jobs/${job.id}`);
          console.log(`Deleted job ${job.id}`);
          return { success: true, jobId: job.id };
        } catch (error) {
          console.error(`Failed to delete job ${job.id}:`, error);
          return { success: false, jobId: job.id, error };
        }
      });

      // Wait for all deletions to complete
      const results = await Promise.allSettled(deletePromises);
      
      // Count successes and failures
      let successCount = 0;
      let failureCount = 0;
      
      results.forEach((result) => {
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

      console.log(`Job clearing completed: ${successCount} deleted, ${failureCount} failed`);
      
      // Clear the React Query cache for jobs
      queryClient.setQueryData(['listJobsApiV1JobsGet'], []);
      
      return { successCount, failureCount };
    } catch (error) {
      console.error('Failed to clear job list:', error);
      throw error;
    }
  }, [queryClient]);

  return {
    clearJobList,
  };
};
