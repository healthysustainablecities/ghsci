import { useCallback, useEffect, useRef } from 'react';
import type { JobResponse } from '../generated/api';
import { sseClient } from '../lib/sseClient';
import type { TaskEvent } from '../types/events';

// Simple debounce hook for batching updates
function useDebouncedCallback<T extends(...args: any[]) => void>(
  callback: T,
  delay: number
): T {
  const timeoutRef = useRef<NodeJS.Timeout | undefined>(undefined);
  const callbackRef = useRef(callback);

  // Update callback ref when callback changes
  useEffect(() => {
    callbackRef.current = callback;
  }, [callback]);

  const debouncedCallback = useCallback(
    ((...args: any[]) => {
      if (timeoutRef.current) {
        clearTimeout(timeoutRef.current);
      }
      timeoutRef.current = setTimeout(() => {
        callbackRef.current(...args);
      }, delay);
    }) as T,
    [delay]
  );

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      if (timeoutRef.current) {
        clearTimeout(timeoutRef.current);
      }
    };
  }, []);

  return debouncedCallback;
}

interface UseTasksSSEOptions {
  tasks: JobResponse[];
  onTaskUpdate: (updater: (tasks: JobResponse[]) => JobResponse[]) => void;
  enabled?: boolean;
  onComplete?: (taskId: string, outputs?: Record<string, string>) => void;
}

/**
 * Hook for managing SSE updates for tasks
 *
 * Features:
 * - Automatic connection management based on task list
 * - Batched updates for better performance (100ms debounce)
 * - Proper cleanup on unmount
 * - Type-safe event handling
 * - Handles rapid task list changes gracefully
 */
export function useTasksSSE({ tasks, onTaskUpdate, enabled = true, onComplete }: UseTasksSSEOptions) {
  // Stable references
  const tasksMapRef = useRef<Map<string, JobResponse>>(new Map());
  const isMountedRef = useRef(true);
  const onTaskUpdateRef = useRef(onTaskUpdate);
  const onCompleteRef = useRef<UseTasksSSEOptions['onComplete']>(onComplete);

  // Batching state
  const pendingUpdatesRef = useRef<Map<string, Partial<JobResponse> & { message?: string }>>(new Map());

  // Update refs when props change
  useEffect(() => {
    onTaskUpdateRef.current = onTaskUpdate;
    tasksMapRef.current = new Map(tasks.map(t => [t.id, t]));
    onCompleteRef.current = onComplete;
  }, [tasks, onTaskUpdate, onComplete]);

  // Batched update function
  const applyBatchedUpdates = useCallback(() => {
    if (pendingUpdatesRef.current.size === 0) return;

    onTaskUpdateRef.current(prev => {
      const updated = [...prev];

      for (const [taskId, update] of pendingUpdatesRef.current) {
        const taskIndex = updated.findIndex(t => t.id === taskId);
        if (taskIndex !== -1) {
          updated[taskIndex] = { ...updated[taskIndex], ...update };
        }
      }

      return updated;
    });

    // Clear pending updates
    pendingUpdatesRef.current.clear();
  }, []);

  // Debounced batched updates (100ms delay)
  const debouncedApplyUpdates = useDebouncedCallback(applyBatchedUpdates, 100);

  // Event handling
  const handleEvent = useCallback((event: TaskEvent) => {
    if (!isMountedRef.current) return;

    // Debug: Log all events received
    if (import.meta.env.DEV) {
      console.log('🔔 SSE Event received:', event);
    }

    // Validate event structure
    if (!event.taskId || !event.type) {
      console.warn('Invalid event received:', event);
      return;
    }

    const task = tasksMapRef.current.get(event.taskId);
    if (!task) {
      // Insert a stub so progress/status can render immediately; REST will hydrate
      onTaskUpdateRef.current(prev => {
        const exists = prev.some(t => t.id === event.taskId);
        if (exists) return prev;
        const now = new Date().toISOString();
        const stub: JobResponse = {
          id: event.taskId,
          indicator_id: '', // Will be populated when we get more info
          status: event.type === 'error' ? 'failed' : (event.type === 'progress' ? 'running' : 'queued'),
          progress: event.type === 'progress' && typeof event.data.progress === 'number'
            ? Math.min(1, Math.max(0, event.data.progress))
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
    }

    const update: Partial<JobResponse> & { message?: string } = {
      modifiedAt: new Date().toISOString(),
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
              onCompleteRef.current?.(event.taskId);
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
            if (!task?.startedAt) update.startedAt = new Date().toISOString();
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

        case 'complete' as any: {
          update.status = 'completed';
          update.finishedAt = new Date().toISOString();
          update.progress = 1.0;
          if ((event.data as any).outputs) {
            (update as any).outputs = (event.data as any).outputs;
          }
          // Primary completion callback path
          try {
            onCompleteRef.current?.(event.taskId, (event.data as any).outputs as any);
          } catch (e) {
            console.warn('onComplete callback failed for complete event:', e);
          }
          break;
        }

        default:
          console.warn('Unknown event type:', event.type);
          return;
      }

      // Batch updates for better performance
      if (Object.keys(update).length > 1) {
        // Check if task exists before adding to batch
        const existingTask = tasksMapRef.current.get(event.taskId);
        if (!existingTask) {
          console.warn('SSE event for unknown task:', event.taskId);
          return;
        }

        // Add to pending updates
        const existingUpdate = pendingUpdatesRef.current.get(event.taskId) || {};
        pendingUpdatesRef.current.set(event.taskId, { ...existingUpdate, ...update });

        // Trigger debounced batch update
        debouncedApplyUpdates();
      }
    } catch (error) {
      console.error('Failed to process event:', error, event);
    }
  }, []); // Empty deps - uses refs only

  // Connection management effect
  useEffect(() => {
    if (!enabled) {
      sseClient.disconnect();
      return;
    }

    const isCurrentlyConnected = sseClient.isConnected();

    if (!isCurrentlyConnected) {
      console.log('🔌 useTasksSSE: Connecting to SSE...');
      sseClient.connect().catch(error => {
        console.error('Failed to connect SSE:', error);
      });
    }
  }, [enabled]);

  // Event subscription effect
  useEffect(() => {
    if (!enabled) return;

    const unsubscribe = sseClient.subscribe(handleEvent);

    return () => {
      unsubscribe();
    };
  }, [enabled, handleEvent]);

  // Cleanup on unmount
  useEffect(() => {
    isMountedRef.current = true;

    return () => {
      if (import.meta.env.DEV) {
        console.log('📦 useTasksSSE: Component unmounting, cleaning up...');
      }

      isMountedRef.current = false;
      // Don't disconnect here - let other components keep the connection alive
    };
  }, []); // Empty dependency array - only run on mount/unmount
}
