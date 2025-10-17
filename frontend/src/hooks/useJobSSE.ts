/**
 * Production-Ready Job SSE Hook
 *
 * Design Principles:
 * - Simple & Focused: Only handles job updates via SSE
 * - Reactive: Automatic reconnection when job list changes
 * - Efficient: Batches updates to prevent excessive re-renders
 * - Type Safe: Full TypeScript support
 * - Memory Safe: Proper cleanup
 * - Robust: Handles edge cases and errors gracefully
 */

import { useCallback, useEffect, useRef } from 'react';
import type { JobResponse } from '../generated/api';
import type { JobEvent } from '../lib/sseClient';
import { sseClient } from '../lib/sseClient';

interface UseJobSSEOptions {
  jobs: JobResponse[];
  onJobUpdate: (updater: (jobs: JobResponse[]) => JobResponse[]) => void;
  enabled?: boolean;
  onComplete?: (jobId: string, outputs?: Record<string, string>) => void;
}

/**
 * Hook for managing SSE updates for jobs
 *
 * Features:
 * - Automatic connection management based on job list
 * - Batched updates for better performance (100ms debounce)
 * - Proper cleanup on unmount
 * - Type-safe event handling
 * - Handles rapid job list changes gracefully
 *
 * @example
 * ```tsx
 * const [jobs, setJobs] = useState<JobResponse[]>([]);
 *
 * useJobSSE({
 *   jobs,
 *   onJobUpdate: setJobs,
 *   enabled: true
 * });
 * ```
 */
export function useJobSSE({ jobs, onJobUpdate, enabled = true, onComplete }: UseJobSSEOptions) {
  // Stable references
  const jobsMapRef = useRef<Map<string, JobResponse>>(new Map());
  const isMountedRef = useRef(true);
  const onJobUpdateRef = useRef(onJobUpdate);
  const onCompleteRef = useRef<UseJobSSEOptions['onComplete']>(onComplete);

  // Update refs when props change
  useEffect(() => {
    onJobUpdateRef.current = onJobUpdate;
    jobsMapRef.current = new Map(jobs.map(j => [j.id, j]));
    onCompleteRef.current = onComplete;
  }, [jobs, onJobUpdate, onComplete]);


  // ==========================================================================
  // Event Handling
  // ==========================================================================

  const handleEvent = useCallback((event: JobEvent) => {
    if (!isMountedRef.current) return;

    // Debug: Log all events received
    if (import.meta.env.DEV) {
      console.log('🔔 SSE Event received:', event);
    }

    // Validate event structure
    if (!event.jobId || !event.type) {
      console.warn('Invalid event received:', event);
      return;
    }

    let job = jobsMapRef.current.get(event.jobId);
    if (!job) {
      // Insert a stub so progress/status can render immediately; REST will hydrate
      onJobUpdateRef.current(prev => {
        const exists = prev.some(j => j.id === event.jobId);
        if (exists) return prev;
        const now = new Date().toISOString();
        const stub: JobResponse = {
          id: event.jobId,
          indicator_id: (event.data.indicator as string) || '',
          status: event.type === 'error' ? 'failed' : (event.type === 'progress' ? 'running' : 'queued'),
          progress: typeof (event.data as any).progress === 'number'
            ? Math.min(1, Math.max(0, (event.data as any).progress as number))
            : 0,
          createdAt: now,
          modifiedAt: now,
          startedAt: null,
          finishedAt: null,
          error: undefined,
          outputs: {},
        } as any;
        return [stub, ...prev];
      });
      // We proceed to process this event; jobsMapRef will update on next render
    }

    // Backend now filters events intelligently, so we process all events we receive

    const update: Partial<JobResponse> & { message?: string } = {
      modifiedAt: new Date().toISOString()
    };

    // Build update based on event type
    try {
      switch (event.type) {
        case 'progress': {
          const progress = event.data.progress as number;
          const step = event.data.step as string;

          if (typeof progress === 'number' && !isNaN(progress)) {
            update.progress = Math.min(1.0, Math.max(0, progress));
          }
          if (step) {
            (update as any).currentStep = step;
          }
          break;
        }

        case 'status': {
          const step = event.data.step as string;
          const message = event.data.message as string;

          // Debug logging
          if (import.meta.env.DEV) {
            console.log('📊 Status event received:', {
              jobId: event.jobId,
              step,
              message,
              fullEvent: event,
              eventData: event.data
            });
          }

          // Store current step for display
          (update as any).currentStep = step;
          (update as any).currentStepMessage = message;

          if (step === 'completed') {
            update.status = 'completed';
            update.finishedAt = new Date().toISOString();
            update.progress = 1.0;
            if (message) (update as any).message = message;
            // Fire completion callback as defensive fallback
            try {
              onCompleteRef.current?.(event.jobId);
            } catch (e) {
              console.warn('onComplete callback failed for status-completed:', e);
            }
          } else if (step === 'failed') {
            update.status = 'failed';
            update.finishedAt = new Date().toISOString();
            if (event.data.error) update.error = event.data.error as string;
            if (message) (update as any).message = message;
          } else if (step === 'queued') {
            update.status = 'queued';
            if (message) (update as any).message = message;
          } else if (step === 'pending') {
            update.status = 'pending';
            if (message) (update as any).message = message;
          } else {
            // Any other step implies running
            update.status = 'running';
            if (!job?.startedAt) update.startedAt = new Date().toISOString();
            if (message) (update as any).message = message;
          }
          break;
        }

        case 'error': {
          update.status = 'failed';
          update.error = (event.data.error as string) || 'Unknown error';
          update.finishedAt = new Date().toISOString();
          break;
        }

        // removed: case 'log' – logs are no longer streamed to the UI

        case 'complete' as any: {
          update.status = 'completed';
          update.finishedAt = new Date().toISOString();
          update.progress = 1.0;
          if ((event.data as any).outputs) {
            (update as any).outputs = (event.data as any).outputs;
          }
          // Primary completion callback path
          try {
            onCompleteRef.current?.(event.jobId, (event.data as any).outputs as any);
          } catch (e) {
            console.warn('onComplete callback failed for complete event:', e);
          }
          break;
        }

        default:
          console.warn('Unknown event type:', event.type);
          return;
      }

      // Apply immediately - only update matching job
      if (Object.keys(update).length > 1) {
        onJobUpdateRef.current(prev => {
          // Ensure we don't create duplicates
          const existingJob = prev.find(j => j.id === event.jobId);
          if (!existingJob) {
            // Job doesn't exist, don't add it here - let REST API handle it
            console.warn('SSE event for unknown job:', event.jobId);
            return prev;
          }

          return prev.map(j => j.id === event.jobId ? { ...j, ...update } : j);
        });
      }
    } catch (error) {
      console.error('Failed to process event:', error, event);
    }
  }, []); // Empty deps - uses refs only

  // ==========================================================================
  // Connection Management
  // ==========================================================================

  // Connection management effect - only depends on enabled, not jobs
  useEffect(() => {
    if (!enabled) {
      sseClient.disconnect();
      return;
    }

    // Always connect when enabled - we'll handle job filtering in the event handler
    const isCurrentlyConnected = sseClient.isConnected();

    console.log('🔌 useJobSSE: Connection decision', {
      enabled,
      isCurrentlyConnected
    });

    // Debounce connection changes to avoid thrashing
    const timeoutId = setTimeout(() => {
      if (!isCurrentlyConnected) {
        console.log('🔌 useJobSSE: Connecting to SSE...');
        // Connect to single channel (no job IDs needed)
        sseClient.connect().catch(error => {
          console.error('Failed to connect SSE:', error);
        });
      }
    }, 150); // 150ms debounce

    return () => {
      clearTimeout(timeoutId);
    };
  }, [enabled]); // Only depend on enabled, not jobs

  // Separate effect for event subscription
  useEffect(() => {
    if (!enabled) return;

    const unsubscribe = sseClient.subscribe(handleEvent);

    return () => {
      unsubscribe();
    };
  }, [enabled]); // handleEvent is stable (empty deps)

  // ==========================================================================
  // Cleanup on Unmount
  // ==========================================================================

  useEffect(() => {
    isMountedRef.current = true;

    return () => {
      if (import.meta.env.DEV) {
        console.log('📦 useJobSSE: Component unmounting, cleaning up...');
      }

      isMountedRef.current = false;
      // Don't disconnect here - let other components keep the connection alive
    };
  }, []); // Empty dependency array - only run on mount/unmount
}
