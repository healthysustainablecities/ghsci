import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import {
    DeleteSweep as DeleteSweepIcon,
    Refresh as RefreshIcon,
} from '@mui/icons-material';
import {
    Box,
    Button,
    ButtonGroup,
    Divider,
    List,
    Paper,
    Stack,
    Tooltip,
    Typography,
} from '@mui/material';
import type { JobResponse, RunIndicatorRequest } from '../../generated/api';
import {
    useCancelJobApiV1JobsJobIdDelete,
    useListIndicatorsApiV1IndicatorsGet,
    useListJobsApiV1JobsGet,
    useRunIndicatorApiV1IndicatorsIndicatorIdRunPost,
} from '../../generated/api';
import { useCommonToasts } from '../../hooks/useCommonToasts';
import { TaskListItem } from './TaskListItem';

interface TasksManagerProps {
  onAddTask?: (addTaskFn: (indicatorId: string, place: string) => void) => void;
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
  const toastsRef = useRef(toasts);
  useEffect(() => {
    toastsRef.current = toasts;
  }, [toasts]);

  // Get indicators data for looking up names
  const indicatorsQuery = useListIndicatorsApiV1IndicatorsGet();
  const indicators = useMemo(
    () => indicatorsQuery.data || [],
    [indicatorsQuery.data]
  );

  // Mutation hooks
  const cancelJobMutation = useCancelJobApiV1JobsJobIdDelete();
  const runIndicatorMutation =
    useRunIndicatorApiV1IndicatorsIndicatorIdRunPost();
  const runIndicatorRef = useRef(runIndicatorMutation.mutateAsync);
  useEffect(() => {
    runIndicatorRef.current = runIndicatorMutation.mutateAsync;
  }, [runIndicatorMutation.mutateAsync]);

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
      setMergedJobs(prev => {
        // Preserve optimistic jobs (temporary IDs) and merge with server data by ID
        const optimistic = prev.filter(j => j.id?.startsWith('temp-'));
        const byId = new Map<string, JobResponse>();

        for (const j of restData.data) byId.set(j.id, j);
        for (const j of optimistic) if (!byId.has(j.id)) byId.set(j.id, j);

        const combined = Array.from(byId.values());
        combined.sort((a, b) => {
          const aTime = new Date(a.createdAt ?? a.modifiedAt ?? 0).getTime();
          const bTime = new Date(b.createdAt ?? b.modifiedAt ?? 0).getTime();
          return bTime - aTime; // newest first
        });

        return combined;
      });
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
        if (import.meta.env.DEV) {
          console.log(
            `🚀 Submitting indicator run for ${indicatorId} with place: ${place}`
          );
        }

        // Prepare the request body exactly as in Python CLI
        const layers: RunIndicatorRequest['layers'] =
          indicatorId === 'way_length'
            ? {
                'street-network': {
                  source_type: 'service',
                  query: { place, network_type: 'walk' },
                },
              }
            : {
                population: {
                  source_type: 'service',
                  query: { place },
                },
              };

        const requestData: RunIndicatorRequest = { parameters: {}, layers };

        if (import.meta.env.DEV) {
          console.log('📤 Request body:', JSON.stringify(requestData, null, 2));
        }

        // Try different parameter names based on the generated API
        const response = await runIndicatorRef.current({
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
          // Invalidate results list so ResultsMapViewer refreshes when new outputs land
          // Invalidate results list so ResultsMapViewer refreshes when new outputs land
          queryClient.invalidateQueries({ queryKey: ['/api/v1/results'] });
        } else {
          console.warn('⚠️ No jobId in response:', response);
          toastsRef.current.showWarning(
            'Task submitted but no job ID returned'
          );
        }
      } catch (error) {
        console.error('❌ Failed to submit indicator run:', error);

        // Remove optimistic job on error
        setMergedJobs(prev => prev.filter(job => job.id !== tempId));
        toastsRef.current.showError('Failed to submit indicator run');
      }
    },
    [queryClient]
  );

  // Stable reference to addTask function - only update when onAddTask prop changes
  useEffect(() => {
    if (onAddTask) {
      onAddTask(addTask);
    }
  }, [onAddTask, addTask]);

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
      <Stack direction="row" spacing={2} mb={2}>
        <Stack
          direction="row"
          spacing={1}
          flexGrow={1}
          justifyContent="flex-end"
        >
          <ButtonGroup
            size="small"
            variant="outlined"
            aria-label="Tasks actions"
          >
            <Tooltip title="Refresh" placement="top">
              <span style={{ display: 'inline-flex' }}>
                <Button
                  onClick={handleRefresh}
                  aria-label="Refresh"
                  sx={{ minWidth: 0, color: 'text.primary' }}
                >
                  <RefreshIcon fontSize="small" />
                </Button>
              </span>
            </Tooltip>
            <Tooltip title="Clear all" placement="top">
              <span style={{ display: 'inline-flex' }}>
                <Button
                  onClick={handleClearJobs}
                  disabled={mergedJobs.length === 0}
                  aria-label="Clear all"
                  sx={{ minWidth: 0, color: 'text.primary' }}
                >
                  <DeleteSweepIcon fontSize="small" />
                </Button>
              </span>
            </Tooltip>
          </ButtonGroup>
        </Stack>
      </Stack>

      {isLoading ? (
        <Box sx={{ p: 2, textAlign: 'center' }}>
          <Typography color="text.secondary">Loading tasks...</Typography>
        </Box>
      ) : mergedJobs.length === 0 ? (
        <Box sx={{ p: 2, textAlign: 'center' }}>
          <Typography color="text.secondary">No tasks found</Typography>
        </Box>
      ) : (
        <List sx={{ width: '100%' }}>
          {[...mergedJobs]
            .sort((a, b) => {
              const aTime = new Date(
                a.createdAt ?? a.modifiedAt ?? 0
              ).getTime();
              const bTime = new Date(
                b.createdAt ?? b.modifiedAt ?? 0
              ).getTime();
              return bTime - aTime;
            })
            .slice(0, MAX_DISPLAY_JOBS)
            .map((job, index, arr) => {
              const indicatorName = getIndicatorName(job.indicator_id);

              return (
                <Box key={job.id}>
                  <TaskListItem
                    job={job}
                    selected={selectedJobId === job.id}
                    showDivider={false}
                    onSelect={handleJobSelect}
                    indicatorName={indicatorName}
                  />

                  {/* Add divider between jobs */}
                  {index < arr.length - 1 && <Divider sx={{ my: 2 }} />}
                </Box>
              );
            })}
        </List>
      )}
    </Paper>
  );
}
