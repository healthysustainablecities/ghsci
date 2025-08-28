import { useState, useCallback, useEffect, useMemo } from 'react';
import { useQueryClient } from '@tanstack/react-query';

import { useListJobsApiV1JobsGet, useListIndicatorsApiV1IndicatorsGet, useRunIndicatorApiV1IndicatorsIndicatorIdRunPost, useCancelJobApiV1JobsJobIdDelete } from '../../generated/api';
import { Paper, Typography, List, Box, Stack, IconButton, Divider, ButtonGroup } from '@mui/material';
import {
  DeleteSweep as DeleteSweepIcon,
  Refresh as RefreshIcon,
} from '@mui/icons-material';
import { useCommonToasts } from '../../hooks/useCommonToasts';
import { TaskListItem } from './TaskListItem';
import type { JobResponse } from '../../generated/api';

interface TasksManagerProps {
  onAddTask?: (
    addTaskFn: (indicatorId: string, place: string) => void
  ) => void;
}

export default function TasksManager({ onAddTask }: TasksManagerProps) {
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const MAX_DISPLAY_JOBS = 4; // show only the last X jobs

  // Use REST API for initial job list
  const {
    data: restData,
    isLoading: isRestLoading,
    refetch: refetchJobs,
  } = useListJobsApiV1JobsGet({
    query: {
      refetchInterval: 8000,
      refetchIntervalInBackground: true,
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
      staleTime: 4000,
    },
  });

  const toasts = useCommonToasts();

  // Get indicators data for looking up names
  const indicatorsQuery = useListIndicatorsApiV1IndicatorsGet();
  const indicators = useMemo(
    () => indicatorsQuery.data?.data || [],
    [indicatorsQuery.data?.data]
  );

  // Mutation hooks
  const cancelJobMutation = useCancelJobApiV1JobsJobIdDelete();
  const runIndicatorMutation = useRunIndicatorApiV1IndicatorsIndicatorIdRunPost();

  // Helper function to get indicator name by ID
  const getIndicatorName = useCallback(
    (indicatorId: string | null | undefined): string => {
      if (!indicatorId) return 'Unknown Indicator';

      // If indicators data is still loading, show the indicator_id as a fallback
      if (indicatorsQuery.isLoading) {
        return indicatorId;
      }

      const indicator = indicators.find(ind => ind.id === indicatorId);

      // If we found the indicator, show its name, otherwise show the indicator_id
      return indicator?.name || indicatorId;
    },
    [indicators, indicatorsQuery.isLoading]
  );

  const [mergedJobs, setMergedJobs] = useState<JobResponse[]>([]);

  // Initialize jobs from REST API
  useEffect(() => {
    if (restData?.data) {
      setMergedJobs(restData.data);
    }
  }, [restData]);

  const isLoading = isRestLoading;

  // Add optimistic task creation and actual API submission
  const addTask = useCallback(
    async (indicatorId: string, place: string = 'Alessandria') => {
      const tempId = `temp-${Date.now()}`;

      // Create optimistic job for immediate UI feedback
      const optimisticJob: JobResponse = {
        id: tempId,
        status: 'pending',
        indicator_id: indicatorId,
        param_hash: `temp-${Date.now()}`,
        createdAt: new Date().toISOString(),
        modifiedAt: new Date().toISOString(),
        outputs: {},
        progress: 0,
      };

      // Add optimistic job to UI
      setMergedJobs(prev => [optimisticJob, ...prev]);

      try {
        console.log(
          `🚀 Submitting indicator run for ${indicatorId} with place: ${place}`
        );

        // Prepare the request body exactly as in Python CLI
        const layers: any =
          indicatorId === 'way_length'
            ? {
                'street-network': {
                  source_type: 'service' as const,
                  query: { place, network_type: 'walk' },
                },
              }
            : {
                population: {
                  source_type: 'service' as const,
                  query: { place },
                },
              };

        const requestData: any = {
          parameters: {},
          layers,
        };

        console.log('📤 Request body:', JSON.stringify(requestData, null, 2));

        // Try different parameter names based on the generated API
        const response = await runIndicatorMutation.mutateAsync({
          indicatorId,
          data: requestData, // Changed from requestBody to data
        });

        // Replace optimistic job with real job data
        if (response.data?.jobId) {
          setMergedJobs(prev =>
            prev.map(job =>
              job.id === tempId
                ? {
                    ...job,
                    id: response.data.jobId,
                    status: 'running',
                  }
                : job
            )
          );
          // Invalidate results list so ResultsMap refreshes when new outputs land
          try {
            // orval exposes the query key helper; but we can use the path key as well
            queryClient.invalidateQueries({ queryKey: ['/api/v1/results'] });
          } catch {}
        } else {
          console.warn('⚠️ No jobId in response:', response);
          toasts.showWarning('Task submitted but no job ID returned');
        }
      } catch (error) {
        console.error('❌ Failed to submit indicator run:', error);

        // Remove optimistic job on error
        setMergedJobs(prev => prev.filter(job => job.id !== tempId));

        
      }
    },
    [runIndicatorMutation, toasts, refetchJobs]
  );

  // Stable reference to addTask function - only update when onAddTask prop changes
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (onAddTask) {
      onAddTask(addTask);
    }
  }, [onAddTask]); // Remove addTask from dependencies to prevent infinite loop

  const handleJobSelect = useCallback(
    (jobId: string) => {
      setSelectedJobId(selectedJobId === jobId ? null : jobId);
    },
    [selectedJobId]
  );

  const handleClearJobs = useCallback(async () => {
    try {
      if (mergedJobs.length === 0) {
        toasts.showSuccess('No tasks to clear');
        return;
      }

      // Delete all jobs one by one using the generated hook
      const deletePromises = mergedJobs.map(async job => {
        try {
          await cancelJobMutation.mutateAsync({ jobId: job.id });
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

      results.forEach(result => {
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
        toasts.showSuccess(`All ${successCount} tasks deleted successfully`);
      } else if (successCount === 0) {
        toasts.showError(`Failed to delete all ${failureCount} tasks`);
      } else {
        toasts.showSuccess(
          `${successCount} tasks deleted, ${failureCount} failed`
        );
      }

      setSelectedJobId(null);

      // Refetch to update the list
      refetchJobs();
    } catch (error) {
      console.error('Failed to clear tasks:', error);
      toasts.showError('Failed to clear tasks');
    }
  }, [mergedJobs, refetchJobs, toasts, cancelJobMutation]);

  const handleRefresh = useCallback(() => {
    refetchJobs();
    toasts.showSuccess('Refreshing task list...');
  }, [refetchJobs, toasts]);

  return (
    <Paper sx={{ p: 3, boxShadow: 0 }}>
      <Stack direction="row" spacing={2} alignItems="center" sx={{ mb: 2 }}>
        <Typography variant="h6" component="h2">
          Tasks Monitoring
        </Typography>

        <Stack
          direction="row"
          spacing={1}
          alignItems="center"
          sx={{ ml: 'auto' }}
        >
          <ButtonGroup size="small" variant="outlined">
            <IconButton
              size="small"
              onClick={handleRefresh}
              title="Refresh task list"
            >
              <RefreshIcon />
            </IconButton>
            <IconButton
              size="small"
              onClick={handleClearJobs}
              disabled={mergedJobs.length === 0}
              title="Clear all tasks"
            >
              <DeleteSweepIcon />
            </IconButton>
          </ButtonGroup>
        </Stack>
      </Stack>

      {isLoading ? (
        <Box sx={{ p: 2, textAlign: 'center' }}>
          <Typography color="text.secondary">Loading tasks...</Typography>
        </Box>
      ) : mergedJobs.length === 0 ? (
        <Box sx={{ p: 2, textAlign: 'center' }}>
          <Typography color="text.secondary">
            No tasks found (mergedJobs length: {mergedJobs.length})
          </Typography>
        </Box>
      ) : (
        <List sx={{ width: '100%' }}>
          {mergedJobs.slice(0, MAX_DISPLAY_JOBS).map((job, index: number) => {
            const indicatorName = getIndicatorName(job.indicator_id);

            return (
              <Box key={`${job.id}-${index}`}>
                <TaskListItem
                  job={job}
                  selected={selectedJobId === job.id}
                  showDivider={false}
                  onSelect={handleJobSelect}
                  indicatorName={indicatorName}
                />

                {/* Add divider between jobs */}
                {index < Math.min(mergedJobs.length, MAX_DISPLAY_JOBS) - 1 && (
                  <Divider sx={{ my: 2 }} />
                )}
              </Box>
            );
          })}
        </List>
      )}
    </Paper>
  );
}
