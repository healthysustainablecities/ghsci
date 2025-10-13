import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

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
import type { JobResponse, RunIndicatorRequest } from '../../generated/api';
import {
    useCancelJobApiV1JobsJobIdDelete,
    useGetSettingsEndpointApiV1SettingsGet,
    useListIndicatorsApiV1IndicatorsGet,
    useListJobsApiV1JobsGet,
    useRunIndicatorApiV1IndicatorsIndicatorIdRunPost,
} from '../../generated/api';
import { useCommonToasts } from '../../hooks/useCommonToasts';
import { useJobSSE } from '../../hooks/useJobSSE';
import { TaskListItem } from './TaskListItem';

interface TasksManagerProps {
  onAddTask?: (addTaskFn: (indicatorId: string, place: string) => void) => void;
  onJobSelect?: (jobId: string | null) => void;
}

export default function TasksManager({ onAddTask, onJobSelect }: TasksManagerProps) {
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const MAX_DISPLAY_JOBS = 4; // show only the last X jobs

  // Use REST API for initial load + safety net (catches missed SSE events)
  const {
    data: restData,
    isLoading: isRestLoading,
    error: restError,
    refetch: refetchJobs,
  } = useListJobsApiV1JobsGet({
    query: {
      refetchInterval: 60000,  // ← Changed from 8000 to 60000 (60s safety net)
      refetchIntervalInBackground: true,
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
      staleTime: 50000,  // ← Changed from 4000 to 50000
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

  // Get settings for active project configuration
  const {
    data: settingsResponse,
    isLoading: settingsLoading,
    error: settingsError,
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
  const mergedJobsRef = useRef<JobResponse[]>([]);
  const indicatorsRef = useRef(indicators);
  const queryClientRef = useRef(queryClient);
  const settingsResponseRef = useRef(settingsResponse);
  const cancelJobMutationRef = useRef(cancelJobMutation);

  // Keep refs in sync with state
  useEffect(() => {
    mergedJobsRef.current = mergedJobs;
  }, [mergedJobs]);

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

  // SSE subscription for real-time updates (primary mechanism)
  const handleJobUpdate = useCallback((updater: (jobs: JobResponse[]) => JobResponse[]) => {
    setMergedJobs(updater);
  }, []);

  useJobSSE({
    jobs: mergedJobs,
    onJobUpdate: handleJobUpdate,
    enabled: true,
  });


  // Notify parent when job selection changes
  useEffect(() => {
    onJobSelect?.(selectedJobId);
  }, [selectedJobId, onJobSelect]);

  // Initialize jobs from REST API
  useEffect(() => {
    if (restData) {
      setMergedJobs(restData);
    }
  }, [restData]);

  const isLoading = isRestLoading;


  if (restError) {
    console.error('🔍 TasksManager: Error fetching jobs:', restError);
  }

  // Add optimistic task creation and actual API submission
  const addTask = useCallback(
    async (indicatorId: string, place: string = 'Alessandria') => {
      // Validate place name before proceeding
      const invalidPlaces = ['unknown location', 'unknown', 'none', 'null', 'undefined', ''];
      if (invalidPlaces.includes(place.toLowerCase().trim())) {
        toastsRef.current.showError(`Invalid location: "${place}". Please select a valid city or region.`);
        return;
      }

      // Check for existing task with same indicator and cancel it
      const existingJob = mergedJobsRef.current.find(job => job.indicator_id === indicatorId);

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
            `🚀 Submitting indicator run for ${indicatorId} with place: ${place}`
          );
        }

        // Get current settings to determine source types
        if (!settingsResponseRef.current) {
          toastsRef.current.showError('Settings not loaded. Please wait and try again.');
          return;
        }

        const config = settingsResponseRef.current.config || {};
        const region = config.region || {};
        const population = config.population || {};
        const network = config.network || {};

        // Determine source types based on configuration
        const populationSourceType = population.type === 'file' ? 'file' : 'service';
        const networkSourceType = 'service'; // Networks are always service-based

        if (import.meta.env.DEV) {
          console.log('📋 Configuration:', { region, population, network });
          console.log('🔧 Source types:', { populationSourceType, networkSourceType });
          console.log('📍 Place from config:', region?.place || region?.place_name || region?.name);
          console.log('📁 Population file:', population?.file);
        }

        // Helper function to build network query from config
        const buildNetworkQuery = (config: any, fallbackPlace?: string): { network_type: string; place?: string } => {
          const region = config.region || {};
          const network = config.network || {};

          const query: any = {
            network_type: network.network_type || 'walk',
          };

          // Only pass place if region type is 'place' or if no region config is available
          // For 'file' and 'bounds', backend reads from settings
          if (region.type === 'place' && region.place) {
            // Use place from region config
            query.place = region.place;
          } else if (fallbackPlace && (!region.type || (region.type === 'place' && !region.place))) {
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
                    ? { path: population.file || 'population.tif' }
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

        // Call the API with correct parameter structure
        console.log('🚀 Making API call...');
        const response = await runIndicatorRef.current({
          indicatorId,
          data: requestData,
        });

        if (import.meta.env.DEV) {
          console.log('📥 Raw API Response:', response);
          console.log('📥 Response type:', typeof response);
          console.log('📥 Response keys:', Object.keys(response || {}));
          console.log('📥 Job ID extracted:', response?.jobId);
          console.log('📥 Full response JSON:', JSON.stringify(response, null, 2));
        }

        // Optimistically insert job and invalidate queries for hydration
        if (response.jobId) {
          setMergedJobs(prev => {
            const exists = prev.some(j => j.id === response.jobId);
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
            } as any;

            // Remove any existing job with the same indicator_id to mimic override
            const filtered = prev.filter(j => j.indicator_id !== indicatorId);
            if (exists) {
              // If the same jobId somehow already exists, just replace the list with filtered + optimistic
              return [optimistic, ...filtered];
            }
            return [optimistic, ...filtered];
          });
          queryClientRef.current.invalidateQueries({ queryKey: ['/api/v1/jobs'] });
          queryClientRef.current.invalidateQueries({ queryKey: ['/api/v1/results'] });
        } else {
          console.warn('⚠️ No jobId in response:', response);
          toastsRef.current.showWarning(
            'Task submitted but no job ID returned'
          );
        }
      } catch (error) {
        console.error('❌ Failed to submit indicator run:', error);
        console.error('❌ Error type:', typeof error);
        console.error('❌ Error details:', {
          name: error?.name,
          message: error?.message,
          stack: error?.stack,
          response: error?.response,
          request: error?.request,
          config: error?.config
        });

        // No optimistic jobs to remove

        // Extract user-friendly error message
        let errorMessage = 'Failed to submit indicator run';
        if (error && typeof error === 'object' && 'response' in error) {
          const axiosError = error as any;
          if (axiosError.response?.status === 500) {
            const errorDetail = axiosError.response?.data?.detail || '';
            if (errorDetail.includes('Invalid place name') || errorDetail.includes('No location found')) {
              errorMessage = `Invalid location: ${place}. Please select a valid city or region.`;
            } else if (errorDetail.includes('geocoding') || errorDetail.includes('nominatim')) {
              errorMessage = `Unable to find location "${place}". Please check the spelling and try a more specific location.`;
            } else {
              errorMessage = `Server error: ${errorDetail}`;
            }
          } else if (axiosError.response?.status === 400) {
            errorMessage = `Invalid request: ${axiosError.response?.data?.detail || 'Please check your input'}`;
          }
        } else if (error && typeof error === 'object' && 'message' in error) {
          errorMessage = (error as Error).message;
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
  }, [onAddTask]);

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

      {restError ? (
        <Alert severity="error" sx={{ mb: 2 }}>
          Failed to load tasks: {restError.message}
          <Button onClick={() => refetchJobs()} sx={{ ml: 2 }}>Retry</Button>
        </Alert>
      ) : isLoading ? (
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
