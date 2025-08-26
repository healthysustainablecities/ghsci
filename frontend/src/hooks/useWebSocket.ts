/**
 * Native WebSocket-based real-time communication for job monitoring
 * Uses native WebSocket API (no external dependencies)
 */
import { useEffect, useState, useCallback } from 'react';
import type { JobResponse } from '../generated/api';

// Define the missing types based on what the hook actually uses
interface JobEvent {
  type: string;
  job_id: string;
  data: {
    status?: string;
    progress?: number;
    indicator_id?: string;
    param_hash?: string;
    startedAt?: string | null;
    finishedAt?: string | null;
    error?: string | null;
    outputs?: Record<string, unknown>;
    step?: string;
    step_number?: number;
    total_steps?: number;
    message?: string;
    [key: string]: unknown;
  };
}

interface GlobalJobEvent {
  jobs: JobResponse[];
  version?: number;
}

interface WebSocketState<T> {
  data: T | null;
  isConnected: boolean;
  error: string | null;
  isReconnecting: boolean;
}

// Global WebSocket manager - single connection for entire app
class GlobalWebSocketManager {
  private static instance: GlobalWebSocketManager;
  private websocket: WebSocket | null = null;
  private subscribers: Set<(state: WebSocketState<any>) => void> = new Set();
  private currentState: WebSocketState<any> = {
    data: null,
    isConnected: false,
    error: null,
    isReconnecting: false,
  };
  private reconnectAttempts = 0;
  private maxReconnectAttempts = 5;
  private reconnectTimeout: NodeJS.Timeout | null = null;

  static getInstance(): GlobalWebSocketManager {
    if (!GlobalWebSocketManager.instance) {
      GlobalWebSocketManager.instance = new GlobalWebSocketManager();
    }
    return GlobalWebSocketManager.instance;
  }

  connect() {
    if (this.websocket?.readyState === WebSocket.OPEN) {
      console.log('🔌 WebSocket already connected');
      return;
    }

    const baseUrl =
      import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1';
    // WebSocket endpoint is at /ws/jobs (relative to base URL)
    const wsUrl = baseUrl.replace('http', 'ws') + '/ws/jobs';
    console.log('🔌 WebSocket connecting to:', wsUrl);

    try {
      this.websocket = new WebSocket(wsUrl);
      this.setupEventHandlers();
    } catch (error) {
      console.error('🔌 WebSocket connection failed:', error);
      this.updateState({
        error: 'Failed to create WebSocket connection',
        isConnected: false,
      });
    }
  }

  private setupEventHandlers() {
    if (!this.websocket) return;

    this.websocket.onopen = () => {
      console.log('🔌 WebSocket connected');
      this.reconnectAttempts = 0;
      this.updateState({
        isConnected: true,
        error: null,
        isReconnecting: false,
      });

      // Send subscription message to get all job updates
      console.log('🔌 WebSocket subscribing to all jobs');
      this.websocket.send(JSON.stringify({ job_id: 'all' }));
    };

    this.websocket.onmessage = event => {
      console.log('🔌 WebSocket message received:', event.data);

      try {
        const message = JSON.parse(event.data);
        console.log('🔌 WebSocket parsed message:', message);

        // Handle different message types from backend
        if (message.type === 'subscribed') {
          console.log('🔌 WebSocket subscription confirmed:', message.job_id);
        } else if (message.type === 'ping') {
          console.log('🔌 WebSocket heartbeat ping received');
        } else if (message.type && message.job_id && message.data) {
          console.log('🔌 WebSocket JobEvent received:', message);

          if (message.type === 'status' || message.type === 'progress') {
            console.log('🔌 WebSocket status/progress update:', message.data);
            this.handleJobUpdate(message);
          } else if (message.type === 'log') {
            console.log('🔌 WebSocket log message:', message.data);
          } else if (message.type === 'error') {
            console.error('🔌 WebSocket job error:', message.data);
          } else if (message.type === 'complete') {
            console.log('🔌 WebSocket job completed:', message.data);
            this.handleJobUpdate(message);
          }
        } else {
          console.log('🔌 WebSocket unknown message format:', message);
        }
      } catch (parseError) {
        console.error('🔌 WebSocket parse error:', parseError);
        this.updateState({ error: 'Failed to parse server data' });
      }
    };

    this.websocket.onclose = event => {
      console.log('🔌 WebSocket closed:', event.code, event.reason);
      this.updateState({ isConnected: false });

      // Attempt to reconnect if not manually closed
      if (
        event.code !== 1000 &&
        this.reconnectAttempts < this.maxReconnectAttempts
      ) {
        this.attemptReconnect();
      }
    };

    this.websocket.onerror = event => {
      console.error('🔌 WebSocket error:', event);
      this.updateState({
        error: 'WebSocket connection error',
        isConnected: false,
      });
    };
  }

  private attemptReconnect() {
    if (this.reconnectAttempts >= this.maxReconnectAttempts) {
      console.log('🔌 WebSocket max reconnect attempts reached');
      this.updateState({
        error: 'Failed to reconnect after multiple attempts',
        isReconnecting: false,
      });
      return;
    }

    this.reconnectAttempts++;
    const delay = Math.min(1000 * Math.pow(2, this.reconnectAttempts), 30000);

    console.log(
      `🔌 WebSocket reconnecting in ${delay}ms (attempt ${this.reconnectAttempts})`
    );
    this.updateState({ isReconnecting: true });

    this.reconnectTimeout = setTimeout(() => {
      this.connect();
    }, delay);
  }

  subscribe(callback: (state: WebSocketState<any>) => void): () => void {
    console.log(
      '🔌 WebSocket adding subscriber, total:',
      this.subscribers.size + 1
    );

    this.subscribers.add(callback);

    // Send current state immediately
    callback(this.currentState);

    // Create connection if this is the first subscriber
    if (this.subscribers.size === 1) {
      this.connect();
    }

    return () => {
      console.log(
        '🔌 WebSocket removing subscriber, total:',
        this.subscribers.size - 1
      );
      this.subscribers.delete(callback);

      // Log subscriber count for debugging
      console.log('🔌 WebSocket remaining subscribers:', this.subscribers.size);

      // Close connection if no more subscribers
      if (this.subscribers.size === 0) {
        this.disconnect();
      }
    };
  }

  private disconnect() {
    console.log('🔌 WebSocket disconnecting');

    if (this.reconnectTimeout) {
      clearTimeout(this.reconnectTimeout);
      this.reconnectTimeout = null;
    }

    if (this.websocket) {
      this.websocket.close(1000, 'Client disconnect');
      this.websocket = null;
    }

    this.updateState({ isConnected: false });
  }

  private updateState(updates: Partial<WebSocketState<any>>) {
    this.currentState = { ...this.currentState, ...updates };

    // Notify all subscribers
    this.subscribers.forEach(callback => {
      callback(this.currentState);
    });
  }



  // Public method to refresh job list (call this to get latest data)
  refreshJobList() {
    console.log('🔌 WebSocket refreshing job list');
    // No need to send any message - just let the backend stream updates
  }

  // Debug method to get current subscriber count
  getSubscriberCount() {
    return this.subscribers.size;
  }

  // Method to get current state without subscribing
  getCurrentState() {
    return this.currentState;
  }

  // Method to load initial jobs from REST API
  loadInitialJobs(jobs: JobResponse[]) {
    this.currentState = {
      ...this.currentState,
      data: {
        jobs: jobs,
        version: Date.now(),
      },
    };
  }

  private handleJobUpdate(message: JobEvent) {
    console.log('🔌 WebSocket handleJobUpdate called with:', message);
    const currentJobs = this.currentState.data?.jobs || [];
    console.log('🔌 WebSocket current jobs before update:', currentJobs);

    const existingJobIndex = currentJobs.findIndex(
      (job: JobResponse) => job.id === message.job_id
    );
    console.log('🔌 WebSocket existing job index:', existingJobIndex);

    if (existingJobIndex >= 0) {
      // Update existing job
      console.log(
        '🔌 WebSocket updating existing job at index:',
        existingJobIndex
      );
      const updatedJobs = [...currentJobs];
      updatedJobs[existingJobIndex] = {
        ...updatedJobs[existingJobIndex],
        ...message.data,
      };
      console.log('🔌 WebSocket updated job:', updatedJobs[existingJobIndex]);

      this.updateState({
        data: { ...this.currentState.data, jobs: updatedJobs },
        error: null,
      });
    } else {
      // Add new job to the list - create a complete JobResponse object from the event data
      console.log('🔌 WebSocket adding new job:', message.job_id);
      const newJob: JobResponse = {
        id: message.job_id,
        indicator_id: message.data?.indicator_id || 'unknown',
        param_hash: message.data?.param_hash || '',
        status: message.data?.status || 'unknown',
        createdAt: new Date().toISOString(),
        startedAt: message.data?.startedAt || null,
        finishedAt: message.data?.finishedAt || null,
        error: message.data?.error || null,
        outputs: message.data?.outputs || {},
        progress: message.data?.progress || 0.0,
        modifiedAt: new Date().toISOString(),
        ...message.data,
      };

      const updatedJobs = [...currentJobs, newJob];
      console.log('🔌 WebSocket new job added:', newJob);
      console.log('🔌 WebSocket total jobs after add:', updatedJobs.length);

      this.updateState({
        data: { ...this.currentState.data, jobs: updatedJobs },
        error: null,
      });
    }

    console.log(
      '🔌 WebSocket state updated, new jobs count:',
      this.currentState.data?.jobs?.length
    );
  }
}

/**
 * Hook for global job monitoring via WebSocket
 */
export function useGlobalJobStream() {
  const [state, setState] = useState<WebSocketState<GlobalJobEvent>>({
    data: null,
    isConnected: false,
    error: null,
    isReconnecting: false,
  });

  const manager = GlobalWebSocketManager.getInstance();

  useEffect(() => {
    console.log('🔌 useGlobalJobStream - Subscribing to WebSocket manager');

    const unsubscribe = manager.subscribe(setState);

    // Cleanup function to unsubscribe when component unmounts
    return () => {
      console.log(
        '🔌 useGlobalJobStream - Unsubscribing from WebSocket manager'
      );
      unsubscribe();
    };
  }, []); // Empty deps - never changes

  // Cleanup effect to prevent subscriber accumulation
  useEffect(() => {
    return () => {
      console.log(
        '🔌 useGlobalJobStream - Component unmounting, ensuring cleanup'
      );
    };
  }, []);

  const reconnect = useCallback(() => {
    // No need to request anything - just let the backend stream updates
  }, [manager]);

  const disconnect = useCallback(() => {
    // No manual disconnect needed - managed by subscription count
  }, []);

  return {
    ...state,
    reconnect,
    disconnect,

    refreshJobList: () => manager.refreshJobList(),
    refetchJobs: () => manager.refreshJobList(),
    getSubscriberCount: () => manager.getSubscriberCount(),
  };
}

/**
 * Hook for individual job monitoring via WebSocket
 */
export function useJobEventStream(jobId: string | null) {
  const [state, setState] = useState<WebSocketState<JobEvent>>({
    data: null,
    isConnected: false,
    error: null,
    isReconnecting: false,
  });

  const manager = GlobalWebSocketManager.getInstance();

  useEffect(() => {
    if (!jobId) return;

    // Don't subscribe to completed/failed/cancelled jobs - they're done!
    // Only subscribe to jobs that are still running (queued, running, etc.)
    const currentGlobalState = manager.getCurrentState();
    if (currentGlobalState?.data?.jobs) {
      const existingJob = currentGlobalState.data.jobs.find(
        (j: JobResponse) => j.id === jobId
      );
      if (existingJob) {
        // If job is already completed/failed/cancelled, just set state and don't subscribe
        if (
          existingJob.status === 'completed' ||
          existingJob.status === 'failed' ||
          existingJob.status === 'cancelled'
        ) {
          setState({
            data: {
              type: 'status',
              job_id: existingJob.id,
              data: {
                status: existingJob.status,
                progress: existingJob.progress,
              },
            },
            isConnected: currentGlobalState.isConnected,
            error: currentGlobalState.error,
            isReconnecting: currentGlobalState.isReconnecting,
          });
          return; // No subscription for finished jobs
        }

        // If job is still running (queued, running), subscribe for updates
      }
    }

    let unsubscribe: (() => void) | undefined;

    unsubscribe = manager.subscribe(globalState => {
      // Extract specific job data from global state
      if (globalState.data?.jobs) {
        const job = globalState.data.jobs.find(
          (j: JobResponse) => j.id === jobId
        );
        if (job) {
          // Auto-unsubscribe when job completes, fails, or is cancelled
          if (
            job.status === 'completed' ||
            job.status === 'failed' ||
            job.status === 'cancelled'
          ) {
            // Immediately unsubscribe to prevent subscriber accumulation
            if (unsubscribe) unsubscribe();
            return;
          }

          setState({
            data: {
              type: 'status',
              job_id: job.id,
              data: {
                status: job.status,
                progress: job.progress,
              },
            },
            isConnected: globalState.isConnected,
            error: globalState.error,
            isReconnecting: globalState.isReconnecting,
          });
        }
      }
    });

    return () => {
      if (unsubscribe) unsubscribe();
    };
  }, [jobId]);

  return {
    ...state,
    reconnect: () => {
      // No need to request anything - just let the backend stream updates
    },
    disconnect: () => {},
    getSubscriberCount: () => manager.getSubscriberCount(),
  };
}

// Export the manager for direct access if needed
export { GlobalWebSocketManager };
