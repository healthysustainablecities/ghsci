import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { TASK_CONFIG } from '../../constants/app';

import {
    DeleteSweep as DeleteSweepIcon,
    Refresh as RefreshIcon,
} from '@mui/icons-material';
import {
    Alert,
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
import type { JobResponse, RunIndicatorRequest, SettingsResponse } from '../../generated/api';
import {
    useCancelJobApiV1JobsJobIdDelete,
    useGetSettingsEndpointApiV1SettingsGet,
    useListIndicatorsApiV1IndicatorsGet,
    useRunIndicatorApiV1IndicatorsIndicatorIdRunPost,
} from '../../generated/api';
import { useActiveProjectName } from '../../hooks/useActiveProjectName';
import { useCommonToasts } from '../../hooks/useCommonToasts';
import { useTasksQuery } from '../../hooks/useTasksQuery';
import { useTasksSSE } from '../../hooks/useTasksSSE';
import { queryKeys } from '../../utils/queryKeys';
import { TaskListItem } from './TaskListItem';

interface TasksManagerProps {
  onAddTask?: (addTaskFn: (indicatorId: string, place: string) => void) => void;
  onTaskSelect?: (taskId: string | null) => void;
}

export default function TasksManager({ onAddTask, onTaskSelect }: TasksManagerProps) {
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const activeProject = useActiveProjectName();

  // Use the new tasks query hook
  const {
    recentTasks,
    isLoading: isRestLoading,
    isFetching: isRestFetching,
    error: restError,
    refetch: refetchJobs,
    clearTasks,
  } = useTasksQuery();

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

  // Get settings for active project configuration
  const {
    data: settingsResponse,
  } = useGetSettingsEndpointApiV1SettingsGet();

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
    (indicatorId: string | null): string => {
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

  const [forceSseWindow, setForceSseWindow] = useState(false);
  // removed isPageVisible; SSE gating uses hasActiveJobs/forceSseWindow only

  // Monitor active project changes to clear stale tasks
  const prevProjectRef = useRef<string | null>(null);

  // Optional developer override to keep SSE always on
  const alwaysOn = ((import.meta as unknown as { env?: Record<string, string> }).env?.VITE_SSE_ALWAYS_ON || '') === 'true';

  // Keep refs in sync with state
  const indicatorsRef = useRef(indicators);
  const queryClientRef = useRef(queryClient);
  const settingsResponseRef = useRef<SettingsResponse | undefined>(settingsResponse as SettingsResponse | undefined);
  const cancelJobMutationRef = useRef(cancelJobMutation);

  useEffect(() => {
    indicatorsRef.current = indicators;
  }, [indicators]);

  useEffect(() => {
    queryClientRef.current = queryClient;
  }, [queryClient]);

  useEffect(() => {
    settingsResponseRef.current = settingsResponse;
  }, [settingsResponse]);

  useEffect(() => {
    cancelJobMutationRef.current = cancelJobMutation;
  }, [cancelJobMutation]);

  // Clear tasks when active project changes
  const [ssePaused, setSsePaused] = useState(false);
  useEffect(() => {
    if (prevProjectRef.current !== null && prevProjectRef.current !== activeProject) {
      if (import.meta.env.DEV) {
        console.log('[TasksManager] Project changed, clearing stale tasks:', {
          from: prevProjectRef.current,
          to: activeProject,
        });
      }
      clearTasks(); // Clear stale tasks immediately
      setSsePaused(true); // Pause SSE until new project's REST hydration completes
    }
    prevProjectRef.current = activeProject;
  }, [activeProject]);

  // Resume SSE once the first REST fetch for the new project completes
  useEffect(() => {
    if (!isRestLoading && !isRestFetching && !!activeProject) {
      setSsePaused(false);
    }
  }, [isRestLoading, isRestFetching, activeProject]);

  // SSE subscription for real-time updates (primary mechanism)
  const handleJobUpdate = useCallback((_updater: (jobs: JobResponse[]) => JobResponse[]) => {
    if (import.meta.env.DEV) {
      console.log('🔄 TasksManager: SSE task update received');
    }
    // Invalidate tasks query to trigger refetch
    queryClient.invalidateQueries({ queryKey: queryKeys.tasks.all });
  }, [queryClient]);

  // Compute whether there are active tasks
  const hasActiveJobs = useMemo(() => {
    return recentTasks.some(j => j.status === 'queued' || j.status === 'running');
  }, [recentTasks]);

  // Track page visibility (optional gating)
  // visibility gating removed per requirement of explicit SSE activation

  // Derive final enabled flag
  const sseEnabled = useMemo(() => {
    if (ssePaused) return false;
    if (alwaysOn) return true;
    // Only enable SSE when there are active jobs or in force window
    return hasActiveJobs || forceSseWindow;
  }, [ssePaused, alwaysOn, hasActiveJobs, forceSseWindow]);

  useTasksSSE({
    tasks: recentTasks,
    onTaskUpdate: handleJobUpdate,
    enabled: sseEnabled,
    onComplete: (taskId?: string) => {
      if (import.meta.env.DEV) {
        console.log('Task completed, invalidating results cache:', { taskId });
      }
      try {
        // Invalidate all results-related queries to ensure badges and results page update
        queryClientRef.current.invalidateQueries({ queryKey: ['/api/v1/results/latest'] });
        queryClientRef.current.invalidateQueries({ queryKey: ['/api/v1/results'] });
        queryClientRef.current.invalidateQueries({ queryKey: ['/api/v1/results/all'] });
        if (import.meta.env.DEV) {
          console.log('Successfully invalidated all results queries');
        }
      } catch (e) {
        console.warn('Failed to invalidate results query:', e);
      }
    },
  });


  // Notify parent when job selection changes
  useEffect(() => {
    onTaskSelect?.(selectedTaskId);
  }, [selectedTaskId, onTaskSelect]);

  // Do not auto-initialize from REST on mount; tasks remain empty until user starts one

  // Refresh jobs when component becomes visible (e.g., navigating back from results)
  useEffect(() => {
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        if (import.meta.env.DEV) {
          console.log('🔄 TasksManager: Page became visible, refreshing jobs');
        }
        refetchJobs();
      }
    };

    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => document.removeEventListener('visibilitychange', handleVisibilityChange);
  }, [refetchJobs]);

  const isLoading = isRestLoading;


  if (restError) {
    console.error('TasksManager: Error fetching jobs:', restError);
  }

  // Add optimistic task creation and actual API submission
  const addTask = useCallback(
    async (indicatorId: string, place = 'Alessandria') => {
      // Validate place name before proceeding
      const invalidPlaces = ['unknown location', 'unknown', 'none', 'null', 'undefined', ''];
      if (invalidPlaces.includes(place.toLowerCase().trim())) {
        toastsRef.current.showError(`Invalid location: "${place}". Please select a valid city or region.`);
        return;
      }

      // Check for existing task with same indicator and cancel it
      const existingJob = recentTasks.find(job => job.indicator_id === indicatorId);

      if (existingJob) {
        try {
          // Cancel/delete the existing job
          await cancelJobMutationRef.current.mutateAsync({ jobId: existingJob.id });
          console.log(`🔄 Cancelled existing job ${existingJob.id} for ${indicatorId}`);
        } catch (error) {
          console.warn('Failed to cancel existing job:', error);
          // Continue anyway - we'll create the new job
        }
      }

      try {
        if (import.meta.env.DEV) {
          console.log(
            `Submitting indicator run for ${indicatorId} with place: ${place}`
          );
        }

        // Get current settings to determine source types
        if (!settingsResponseRef.current) {
          toastsRef.current.showError('Settings not loaded. Please wait and try again.');
          return;
        }

        const cfgObj = settingsResponseRef.current?.config as unknown as Record<string, unknown> | undefined;
        const config: Record<string, unknown> = cfgObj || {};
        const region = (config.region as Record<string, unknown>) || {};
        const population = (config.population as Record<string, unknown>) || {};
        const network = (config.network as Record<string, unknown>) || {};

        // Determine source types based on configuration
        const populationSourceType = population.type === 'file' ? 'file' : 'service';
        const networkSourceType = 'service'; // Networks are always service-based

        if (import.meta.env.DEV) {
          console.log('Configuration:', { region, population, network });
          console.log('Source types:', { populationSourceType, networkSourceType });
          console.log('Place from config:', region?.place || region?.place_name || region?.name);
          console.log('Population file:', population?.file);
        }

        // Helper function to build network query from config
        const buildNetworkQuery = (cfg: Record<string, unknown>, fallbackPlace?: string): { network_type: string; place?: string } => {
          const regionCfg = (cfg.region as { type?: string; place?: string } | undefined) ?? {};
          const networkCfg = (cfg.network as { network_type?: string } | undefined) ?? {};

          const query: { network_type: string; place?: string } = {
            network_type: networkCfg.network_type || 'walk',
          };

          // Only pass place if region type is 'place' or if no region config is available
          // For 'file' and 'bounds', backend reads from settings
          if (regionCfg.type === 'place' && regionCfg.place) {
            // Use place from region config
            query.place = regionCfg.place as string;
          } else if (fallbackPlace && (!regionCfg.type || (regionCfg.type === 'place' && !regionCfg.place))) {
            // Use fallback place only if no region config or if region type is place but no place specified
            query.place = fallbackPlace;
          }

          return query;
        };

        // Prepare the request body based on configuration
          const layers: RunIndicatorRequest['layers'] =
          indicatorId === 'way_length'
            ? {
                'street-network': {
                  source_type: networkSourceType,
                  query: buildNetworkQuery(config, place),
                },
              }
            : {
                population: {
                  source_type: populationSourceType,
                  ...(populationSourceType === 'file'
                    ? { path: (population.file as string | undefined) ?? 'population.tif' }
                    : { query: { place } }
                  ),
                },
              };

        const requestData: RunIndicatorRequest = { parameters: {}, layers };

        if (import.meta.env.DEV) {
          console.log('📤 Request body:', JSON.stringify(requestData, null, 2));
          console.log('🔗 API Endpoint:', `/api/v1/indicators/${indicatorId}/run`);
          console.log('📋 Request parameters:', { indicatorId, data: requestData });
        }

        // Ensure SSE is enabled immediately to catch queued/progress events
        setForceSseWindow(true);
        setTimeout(() => setForceSseWindow(false), 20000);

        // Call the API with correct parameter structure
        console.log('🚀 Making API call...');
        const response = await runIndicatorRef.current({
          indicatorId,
          data: requestData,
        });

        if (import.meta.env.DEV) {
          console.log('📥 Raw API Response:', response);
          console.log('📥 Response type:', typeof response);
          const responseObj = (response as unknown as Record<string, unknown>) || {};
          console.log('📥 Response keys:', Object.keys(responseObj));
          console.log('📥 Task ID extracted:', response?.jobId);
          console.log('📥 Full response JSON:', JSON.stringify(response, null, 2));
        }

        // Optimistically insert job and invalidate queries for hydration
        if (response.jobId) {
          // Optimistically add the new job to the query cache
          queryClient.setQueryData(queryKeys.tasks.list({}), (oldData: any) => {
            if (!oldData) return oldData;
            const exists = oldData.some((j: any) => j.id === response.jobId);
            const now = new Date().toISOString();
            const optimistic: JobResponse = {
              id: response.jobId,
              indicator_id: indicatorId,
              status: 'queued',
              progress: 0,
              createdAt: now,
              modifiedAt: now,
              startedAt: null,
              finishedAt: null,
              error: null,
              outputs: {},
            } as unknown as JobResponse;

            // Remove any existing job with the same indicator_id to mimic override
            const filtered = oldData.filter((j: any) => j.indicator_id !== indicatorId);
            if (exists) {
              // If the same jobId somehow already exists, just replace the list with filtered + optimistic
              return [optimistic, ...filtered];
            }
            return [optimistic, ...filtered];
          });
          queryClientRef.current.invalidateQueries({ queryKey: ['/api/v1/jobs'] });
          queryClientRef.current.invalidateQueries({ queryKey: ['/api/v1/results'] });
        } else {
          console.warn('⚠️ No jobId in response:', response as unknown);
          toastsRef.current.showWarning(
            'Task submitted but no job ID returned'
          );
        }
      } catch (error: unknown) {
        console.error('❌ Failed to submit indicator run:', error);

        // No optimistic jobs to remove

        // Extract user-friendly error message
        let errorMessage = 'Failed to submit indicator run';
        type AxiosLikeError = { response?: { status?: number; data?: { detail?: string } } } & { message?: string };
        const maybeAxios = error as AxiosLikeError;
        if (maybeAxios && typeof maybeAxios === 'object' && maybeAxios.response) {
          if (maybeAxios.response?.status === 500) {
            const errorDetail = maybeAxios.response?.data?.detail || '';
            if (errorDetail.includes('Invalid place name') || errorDetail.includes('No location found')) {
              errorMessage = `Invalid location: ${place}. Please select a valid city or region.`;
            } else if (errorDetail.includes('geocoding') || errorDetail.includes('nominatim')) {
              errorMessage = `Unable to find location "${place}". Please check the spelling and try a more specific location.`;
            } else {
              errorMessage = `Server error: ${errorDetail}`;
            }
          } else if (maybeAxios.response?.status === 400) {
            errorMessage = `Invalid request: ${maybeAxios.response?.data?.detail || 'Please check your input'}`;
          }
        } else if (maybeAxios && typeof maybeAxios.message === 'string') {
          errorMessage = maybeAxios.message;
        }

        toastsRef.current.showError(errorMessage);
      }
    },
    []
  );

  // Stable reference to addTask function - only update when onAddTask prop changes
  useEffect(() => {
    if (onAddTask) {
      onAddTask(addTask);
    }
  }, [onAddTask, addTask]);

  const handleJobSelect = useCallback(
    (taskId: string) => {
      setSelectedTaskId(selectedTaskId === taskId ? null : taskId);
    },
    [selectedTaskId]
  );

  const handleClearJobs = useCallback(async () => {
    try {
      if (recentTasks.length === 0) {
        toasts.showSuccess('No tasks to clear');
        return;
      }

      // Delete all jobs one by one using the generated hook
      const deletePromises = recentTasks.map(async job => {
        try {
          await cancelJobMutation.mutateAsync({ jobId: job.id });
          return { success: true, taskId: job.id };
        } catch (error) {
          console.error(`Failed to delete task ${job.id}:`, error);
          return { success: false, taskId: job.id, error };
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

      setSelectedTaskId(null);

      // Refetch to update the list
      refetchJobs();
    } catch (error) {
      console.error('Failed to clear tasks:', error);
      toasts.showError('Failed to clear tasks');
    }
  }, [recentTasks, refetchJobs, toasts, cancelJobMutation]);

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
                  disabled={recentTasks.length === 0}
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

      {restError ? (
        <Alert severity="error" sx={{ mb: 2 }}>
          Failed to load tasks: {restError.message}
          <Button onClick={() => refetchJobs()} sx={{ ml: 2 }}>Retry</Button>
        </Alert>
      ) : isLoading ? (
        <Box sx={{ p: 2, textAlign: 'center' }}>
          <Typography color="text.secondary">Loading tasks...</Typography>
        </Box>
      ) : recentTasks.length === 0 ? (
        <Box sx={{ p: 2, textAlign: 'center' }}>
          <Typography color="text.secondary">No tasks found</Typography>
        </Box>
      ) : (
        <List sx={{ width: '100%' }}>
          {[...recentTasks]
            .sort((a, b) => {
              const aTime = new Date(
                a.createdAt ?? a.modifiedAt ?? 0
              ).getTime();
              const bTime = new Date(
                b.createdAt ?? b.modifiedAt ?? 0
              ).getTime();
              return bTime - aTime;
            })
            .slice(0, TASK_CONFIG.MAX_DISPLAY_TASKS)
            .map((job, index, arr) => {
              const indicatorName = getIndicatorName(job.indicator_id);

              return (
                <Box key={job.id}>
                  <TaskListItem
                    job={job}
                    selected={selectedTaskId === job.id}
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
