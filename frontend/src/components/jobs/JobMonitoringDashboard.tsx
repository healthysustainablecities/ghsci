import { useState, useCallback, useEffect } from 'react';
import {
  Paper,
  Typography,
  List,
  Box,
  Stack,
  IconButton,
  Divider,
  ButtonGroup,
} from '@mui/material';
import {
  DeleteSweep as DeleteSweepIcon,
  Refresh as RefreshIcon,
} from '@mui/icons-material';
import { useCommonToasts } from '../../hooks/useCommonToasts';
import { JobListItem } from './JobListItem';

import type { JobResponse } from '../../generated/api';
import { useGlobalJobStream } from '../../hooks/useWebSocket';
import { useListIndicatorsApiV1IndicatorsGet, useListJobsApiV1JobsGet, useCancelJobApiV1JobsJobIdDelete } from '../../generated/api';
import RasterMap from './RasterMap';

export default function JobMonitoringDashboard() {
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);

  // Use REST API for initial job list
  const {
    data: restData,
    isLoading: isRestLoading,
    refetch: refetchJobs,
  } = useListJobsApiV1JobsGet();

  // Use WebSocket for real-time updates
  const { data: wsData, isConnected: isWsConnected } = useGlobalJobStream();

  const toasts = useCommonToasts();

  // Get indicators data for looking up names
  const indicatorsQuery = useListIndicatorsApiV1IndicatorsGet();
  const indicators = indicatorsQuery.data?.data || [];

  // Helper function to get indicator name by ID
  const getIndicatorName = useCallback((indicatorId: string | null | undefined): string => {
    if (!indicatorId) return 'Unknown Indicator';
    
    // If indicators data is still loading, show the indicator_id as a fallback
    if (indicatorsQuery.isLoading) {
      return indicatorId;
    }
    
    const indicator = indicators.find(ind => ind.id === indicatorId);
    
    // If we found the indicator, show its name, otherwise show the indicator_id
    return indicator?.name || indicatorId;
  }, [indicators, indicatorsQuery.isLoading]);

  // Merge REST API data with WebSocket real-time updates
  const [mergedJobs, setMergedJobs] = useState<JobResponse[]>([]);

  // Initialize and merge jobs from both REST API and WebSocket
  useEffect(() => {
    // Start with REST API data - extract data from AxiosResponse
    let jobs: JobResponse[] = restData?.data || [];
    
    // Merge with WebSocket real-time data if available
    if (wsData?.jobs && Array.isArray(wsData.jobs)) {
      // Create a map of existing jobs for quick lookup
      const existingJobsMap = new Map(jobs.map((job: JobResponse) => [job.id, job]));
      
      // Update existing jobs and add new ones from WebSocket
      wsData.jobs.forEach(wsJob => {
        if (existingJobsMap.has(wsJob.id)) {
          // Update existing job with real-time data (keep REST API data for title, etc.)
          const existingJob = existingJobsMap.get(wsJob.id)!;
          existingJobsMap.set(wsJob.id, { 
            ...existingJob,  // Keep complete REST API data (title, indicator_id, etc.)
            ...wsJob,        // Override with real-time updates (status, progress, etc.)
          });
        } else {
          // New job from WebSocket - create minimal job data
          const minimalJob: JobResponse = {
            id: wsJob.id,
            indicator_id: wsJob.indicator_id || 'unknown',
            param_hash: wsJob.param_hash || '',
            status: wsJob.status || 'unknown',
            createdAt: wsJob.createdAt || new Date().toISOString(),
            startedAt: wsJob.startedAt || null,
            finishedAt: wsJob.finishedAt || null,
            error: wsJob.error || null,
            outputs: wsJob.outputs || {},
            progress: wsJob.progress || 0.0,
            modifiedAt: wsJob.modifiedAt || new Date().toISOString(),
          };
          existingJobsMap.set(wsJob.id, minimalJob);
          
          // Note: REST API will naturally refresh and provide complete job data
          // No need to manually trigger refetchJobs() - this was causing CanceledError
        }
      });
      
      // Convert back to array and sort by creation time (newest first)
      jobs = Array.from(existingJobsMap.values()).sort((a: JobResponse, b: JobResponse) => 
        new Date(b.createdAt).getTime() - new Date(a.createdAt).getTime()
      );
    }
    
    setMergedJobs(jobs);
  }, [restData, wsData?.jobs, refetchJobs]);

  const isLoading = isRestLoading; // Remove isReconnecting

  const handleJobSelect = useCallback(
    (jobId: string) => {
      setSelectedJobId(selectedJobId === jobId ? null : jobId);
    },
    [selectedJobId]
  );

  const cancelJobMutation = useCancelJobApiV1JobsJobIdDelete();

  const handleClearJobs = useCallback(async () => {
    try {
      if (mergedJobs.length === 0) {
        toasts.showSuccess('No jobs to clear');
        return;
      }
      
      // Delete all jobs one by one using the generated hook
      const deletePromises = mergedJobs.map(async (job) => {
        try {
          await cancelJobMutation.mutateAsync({ jobId: job.id });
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

      // Show appropriate message
      if (failureCount === 0) {
        toasts.showSuccess(`All ${successCount} jobs deleted successfully`);
      } else if (successCount === 0) {
        toasts.showError(`Failed to delete all ${failureCount} jobs`);
      } else {
        toasts.showSuccess(`${successCount} jobs deleted, ${failureCount} failed`);
      }

      setSelectedJobId(null);
      
      // Refetch to update the list
      refetchJobs();
      
    } catch (error) {
      console.error('Failed to clear jobs:', error);
      toasts.showError('Failed to clear jobs');
    }
  }, [mergedJobs, refetchJobs, toasts]);

  const handleRefresh = useCallback(() => {
    refetchJobs();
    toasts.showSuccess('Refreshing job list...');
  }, [refetchJobs, toasts]);

  return (
    <Paper sx={{ p: 3, boxShadow: 0 }}>

      <Stack direction="row" spacing={2} alignItems="center" sx={{ mb: 2 }}>
        <Typography variant="h6" component="h2">
          Tasks
        </Typography>

        <Stack direction="row" spacing={1} alignItems="right" width="100%" justifyContent="flex-end">
          <ButtonGroup size="small" variant="outlined" >
            <IconButton
              size="small"
              onClick={handleRefresh}
              title="Refresh job list"
            >
              <RefreshIcon />
            </IconButton>
            <IconButton
              size="small"
              onClick={handleClearJobs}
              disabled={mergedJobs.length === 0}
              title="Clear all jobs"
            >
              <DeleteSweepIcon />
            </IconButton>
          </ButtonGroup>
        </Stack>
        
        

      </Stack>

      {isLoading ? (
        <Box sx={{ p: 2, textAlign: 'center' }}>
          <Typography color="text.secondary">Loading jobs...</Typography>
        </Box>
      ) : mergedJobs.length === 0 ? (
        <Box sx={{ p: 2, textAlign: 'center' }}>
          <Typography color="text.secondary">No jobs found</Typography>
        </Box>
      ) : (
        <List sx={{ width: '100%' }}>
          {Array.isArray(mergedJobs) &&
            mergedJobs.map((job, index: number) => {
              const indicatorName = getIndicatorName(job.indicator_id);
              
              return (
                <Box key={job.id}>
                  <JobListItem
                    job={job}
                    selected={selectedJobId === job.id}
                    showDivider={false}
                    onSelect={handleJobSelect}
                    indicatorName={indicatorName}
                  />
                
                             {/* Show raster map below each completed job with outputs */}
             {job.status === 'completed' && job.outputs && Object.keys(job.outputs).length > 0 && (
               <Box sx={{ ml: 2, mr: 2, mb: 2 }}>
                 <RasterMap job={job} height={500} />
               </Box>
             )}
                                 
                {/* Add divider between jobs */}
                {index < mergedJobs.length - 1 && <Divider sx={{ my: 2 }} />}
              </Box>
            );
            })}
        </List>
      )}
      
     
    </Paper>
  );
}
