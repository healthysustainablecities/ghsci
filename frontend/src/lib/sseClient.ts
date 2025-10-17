/**
 * Production-Ready SSE Client for Real-Time Job Updates
 *
 * Design Principles:
 * - Single Responsibility: Only handles SSE connection management
 * - Simple & Maintainable: No over-engineering
 * - Robust: Automatic reconnection with exponential backoff
 * - Memory Safe: Proper cleanup and no leaks
 * - Type Safe: Full TypeScript support
 */

import { fetchEventSource } from '@microsoft/fetch-event-source';

// ============================================================================
// Types
// ============================================================================

export interface JobEvent {
  jobId: string;
  type: 'progress' | 'status' | 'log' | 'heartbeat' | 'error';
  data: Record<string, unknown>;
  timestamp: string;
}

export type ConnectionState = 'disconnected' | 'connecting' | 'connected' | 'error';

export type EventHandler = (event: JobEvent) => void;
export type ConnectionStateHandler = (state: ConnectionState, error?: Error) => void;

interface SSEClientConfig {
  baseUrl: string;
  reconnectDelay: number;
  maxReconnectDelay: number;
  maxReconnectAttempts: number;
  heartbeatTimeout: number;
  connectionTimeout: number;
}

// ============================================================================
// SSE Client
// ============================================================================

export class SSEClient {
  private config: SSEClientConfig;
  private abortController: AbortController | null = null;
  private reconnectTimer: NodeJS.Timeout | null = null;
  private heartbeatTimer: NodeJS.Timeout | null = null;
  private connectionTimeoutTimer: NodeJS.Timeout | null = null;

  private connectionState: ConnectionState = 'disconnected';
  private reconnectAttempt = 0;
  private lastHeartbeat: Date | null = null;

  private eventHandlers = new Set<EventHandler>();
  private stateHandlers = new Set<ConnectionStateHandler>();

  private isShuttingDown = false;
  private isConnecting = false;

  constructor(config: Partial<SSEClientConfig> = {}) {
    // Determine default base URL: prefer explicit config, else 8000
    const envBase = (typeof import.meta !== 'undefined' && (import.meta as any).env)
      ? ((import.meta as any).env.VITE_API_BASE_URL || (import.meta as any).env.VITE_API_BASE)
      : undefined;
    const resolvedBase = typeof config.baseUrl === 'string' && config.baseUrl.length > 0
      ? config.baseUrl
      : (envBase || 'http://localhost:8000');

    this.config = {
      baseUrl: resolvedBase,
      reconnectDelay: config.reconnectDelay || 1000, // More reasonable initial retry
      maxReconnectDelay: config.maxReconnectDelay || 10000, // Higher max delay
      maxReconnectAttempts: config.maxReconnectAttempts || 20, // More attempts
      heartbeatTimeout: config.heartbeatTimeout || 60000, // Allow > server heartbeat
      connectionTimeout: config.connectionTimeout || 15000, // Longer connection timeout
    };

    // Listen for online/offline events
    if (typeof window !== 'undefined') {
      window.addEventListener('online', this.handleOnline);
      window.addEventListener('offline', this.handleOffline);
    }
  }

  // ==========================================================================
  // Public API
  // ==========================================================================

  /**
   * Connect to SSE stream for specific jobs
   */
  async connect(): Promise<void> {
    // Prevent concurrent connection attempts
    if (this.isConnecting) {
      if (import.meta.env.DEV) {
        console.log('🔌 SSEClient: Connection already in progress');
      }
      return;
    }

    // Check if already connected
    if (this.connectionState === 'connected') {
      if (import.meta.env.DEV) {
        console.log('🔌 SSEClient: Already connected');
      }
      return;
    }

    // Check if we've exceeded max reconnection attempts
    if (this.reconnectAttempt >= this.config.maxReconnectAttempts) {
      if (import.meta.env.DEV) {
        console.error('🔌 SSEClient: Max reconnection attempts exceeded');
      }
      this.updateConnectionState('error', new Error('Max reconnection attempts exceeded'));
      return;
    }

    // Disconnect existing connection
    if (this.abortController || this.connectionState !== 'disconnected') {
      this.disconnect();
    }

    // Reset state for new connection
    this.isShuttingDown = false;

    await this.establishConnection();
  }

  /**
   * Disconnect from SSE stream
   */
  disconnect(): void {
    if (import.meta.env.DEV) {
      console.log('🔌 SSEClient: Disconnecting...');
    }

    this.isShuttingDown = true;
    this.isConnecting = false;

    this.clearAllTimers();

    if (this.abortController) {
      try {
        this.abortController.abort();
      } catch (error) {
        // AbortController.abort() can throw in some browsers
        console.error('🔌 SSEClient: Error aborting connection:', error);
      }
      this.abortController = null;
    }

    this.updateConnectionState('disconnected');
    this.reconnectAttempt = 0;
    this.lastHeartbeat = null;

    if (import.meta.env.DEV) {
      console.log('🔌 SSEClient: Disconnected');
    }
  }

  /**
   * Subscribe to events
   */
  subscribe(handler: EventHandler): () => void {
    if (typeof handler !== 'function') {
      throw new Error('Handler must be a function');
    }

    this.eventHandlers.add(handler);

    return () => {
      this.eventHandlers.delete(handler);
    };
  }

  /**
   * Subscribe to connection state changes
   */
  onStateChange(handler: ConnectionStateHandler): () => void {
    if (typeof handler !== 'function') {
      throw new Error('Handler must be a function');
    }

    this.stateHandlers.add(handler);

    // Immediately notify of current state
    try {
      handler(this.connectionState);
    } catch (error) {
      console.error('🔌 SSEClient: State handler error on subscribe:', error);
    }

    return () => {
      this.stateHandlers.delete(handler);
    };
  }

  /**
   * Get current state
   */
  getState(): ConnectionState {
    return this.connectionState;
  }

  /**
   * Check if connected
   */
  isConnected(): boolean {
    return this.connectionState === 'connected';
  }

  /**
   * Reset reconnection attempts (useful after successful recovery)
   */
  resetReconnectAttempts(): void {
    this.reconnectAttempt = 0;
  }

  /**
   * Destroy instance and clean up all resources
   */
  destroy(): void {
    this.disconnect();
    this.eventHandlers.clear();
    this.stateHandlers.clear();

    if (typeof window !== 'undefined') {
      window.removeEventListener('online', this.handleOnline);
      window.removeEventListener('offline', this.handleOffline);
    }
  }

  // ==========================================================================
  // Connection Management
  // ==========================================================================

  private async establishConnection(): Promise<void> {
    if (this.isShuttingDown) return;

    this.isConnecting = true;
    this.updateConnectionState('connecting');

    // Use specific job IDs for targeted events
    // Check if baseUrl already contains /api/v1 to avoid duplication
    const baseUrl = this.config.baseUrl?.replace(/\/$/, '') || 'http://localhost:8000';
    const path = baseUrl.includes('/api/v1')
      ? `/sse/jobs/stream?job_id=all&last_event_id=0`
      : `/api/v1/sse/jobs/stream?job_id=all&last_event_id=0`;
    const url = `${baseUrl}${path}`;

    if (import.meta.env.DEV) {
      console.log('🔌 SSEClient: Connecting to:', url);
      console.log('🔌 SSEClient: Attempt', this.reconnectAttempt + 1, 'of', this.config.maxReconnectAttempts);
    }

    // Set connection timeout
    this.connectionTimeoutTimer = setTimeout(() => {
      if (this.isConnecting) {
        if (import.meta.env.DEV) {
          console.warn('🔌 SSEClient: Connection timeout');
        }
        this.handleError(new Error('Connection timeout'));
      }
    }, this.config.connectionTimeout);

    this.abortController = new AbortController();
    const currentAbortController = this.abortController;

    const self = this; // Capture this for callbacks

    try {
      await fetchEventSource(url, {
        method: 'GET',
        // Avoid non-simple request headers to prevent CORS preflight
        mode: 'cors',
        signal: currentAbortController.signal,

        onmessage(event) {
          self.lastHeartbeat = new Date();
          if (import.meta.env.DEV) {
            console.log('🔌 SSEClient: Message received:', event);
          }
          self.handleMessage(event);
        },

        onerror(error) {
          // Clear connection timeout
          if (self.connectionTimeoutTimer) {
            clearTimeout(self.connectionTimeoutTimer);
            self.connectionTimeoutTimer = null;
          }

          if (import.meta.env.DEV) {
            console.error('🔌 SSEClient: Connection error:', error);
          }

          // Don't reconnect if we're shutting down or aborted
          if (self.isShuttingDown || currentAbortController.signal.aborted) {
            throw error; // Stop retrying
          }

          self.isConnecting = false;
          self.handleError(error);

          // Throw to stop fetchEventSource's internal retry
          throw error;
        },

        onclose() {
          // Clear connection timeout
          if (self.connectionTimeoutTimer) {
            clearTimeout(self.connectionTimeoutTimer);
            self.connectionTimeoutTimer = null;
          }

          if (import.meta.env.DEV) {
            console.log('🔌 SSEClient: Connection closed');
          }

          self.isConnecting = false;

          // Only reconnect if we didn't intentionally disconnect
          if (!self.isShuttingDown && self.connectionState !== 'disconnected') {
            self.scheduleReconnect();
          }
        },

        // Disable built-in retry to use our own logic
        openWhenHidden: true,
        // Add keep-alive and connection management
        onopen: async (response) => {
          if (import.meta.env.DEV) {
            console.log('🔌 SSEClient: onopen called, status:', response.status, 'content-type:', response.headers.get('content-type'));
          }

          // Clear connection timeout
          if (self.connectionTimeoutTimer) {
            clearTimeout(self.connectionTimeoutTimer);
            self.connectionTimeoutTimer = null;
          }

          // Treat 503 (server shutting down) as terminal: disconnect and do not reconnect
          if (response.status === 503) {
            if (import.meta.env.DEV) {
              console.warn('🔌 SSEClient: Server shutting down (503). Disconnecting without retry.');
            }
            self.isShuttingDown = true;
            self.disconnect();
            return; // Stop open handler
          }

          if (response.ok) {
            const contentType = response.headers.get('content-type');

            if (contentType?.includes('text/event-stream')) {
              self.isConnecting = false;
              self.updateConnectionState('connected');
              self.reconnectAttempt = 0; // Reset on successful connection
              self.lastHeartbeat = new Date();
              self.startHeartbeatMonitor();

              if (import.meta.env.DEV) {
                console.log('🔌 SSEClient: Connected successfully');
                console.log('🔌 SSEClient: Waiting for events...');
              }
            } else {
              if (import.meta.env.DEV) {
                console.error('🔌 SSEClient: Wrong content type:', contentType);
              }
              throw new Error(`Invalid content-type: ${contentType}`);
            }
          } else {
            if (import.meta.env.DEV) {
              console.error('🔌 SSEClient: HTTP error:', response.status, response.statusText);
            }
            throw new Error(`HTTP ${response.status}: ${response.statusText}`);
          }
        },
      });
    } catch (error) {
      this.isConnecting = false;

      // Clear connection timeout
      if (this.connectionTimeoutTimer) {
        clearTimeout(this.connectionTimeoutTimer);
        this.connectionTimeoutTimer = null;
      }

      if (!this.isShuttingDown && !currentAbortController.signal.aborted) {
        this.handleError(error as Error);
      }
    }
  }

  private handleMessage(message: { event?: string; data: string; id?: string }): void {
    try {
      // Skip empty messages
      if (!message.data || message.data.trim() === '') {
        return;
      }

      // Handle special ping/comment messages
      if (message.data.startsWith(':')) {
        return;
      }

      const data = JSON.parse(message.data);
      const eventType = message.event || data.type || 'message';

      if (import.meta.env.DEV) {
        console.log('🔌 SSEClient: Raw event data:', { eventType, data, message });
      }

      // Handle heartbeat
      if (eventType === 'heartbeat') {
        if (import.meta.env.DEV) {
          console.log('🔌 SSEClient: Heartbeat received');
        }
        return;
      }

      // Create job event - backend sends data in nested structure
      const jobEvent: JobEvent = {
        jobId: data.job_id || data.jobId || '', // Backend sends job_id
        type: eventType as JobEvent['type'],
        data: data.data || {}, // Backend nests the actual data in data.data
        timestamp: data.timestamp || new Date().toISOString(),
      };

      // Validate job event
      if (!jobEvent.jobId) {
        console.warn('🔌 SSEClient: Event missing job_id:', data);
        return;
      }

      // No client-side filtering - backend sends all events via job_id=all

      if (import.meta.env.DEV) {
        console.log('🔌 SSEClient: Event received:', jobEvent.type, 'for job:', jobEvent.jobId);
      }

      // Notify all handlers (use Array.from to avoid issues with Set mutation during iteration)
      const handlers = Array.from(this.eventHandlers);
      for (const handler of handlers) {
        try {
          handler(jobEvent);
        } catch (error) {
          console.error('🔌 SSEClient: Handler error:', error);
        }
      }

    } catch (error) {
      console.error('🔌 SSEClient: Failed to parse message:', error, 'Data:', message.data);
    }
  }

  private handleError(error: Error): void {
    this.stopHeartbeatMonitor();
    this.updateConnectionState('error', error);
    this.scheduleReconnect();
  }

  private scheduleReconnect(): void {
    // Don't schedule if already scheduled, shutting down, or exceeded max attempts
    if (this.reconnectTimer || this.isShuttingDown || this.reconnectAttempt >= this.config.maxReconnectAttempts) {
      if (this.reconnectAttempt >= this.config.maxReconnectAttempts) {
        if (import.meta.env.DEV) {
          console.error('🔌 SSEClient: Max reconnection attempts reached');
        }
        this.updateConnectionState('error', new Error('Max reconnection attempts exceeded'));
      }
      return;
    }

    // Exponential backoff with jitter
    const baseDelay = this.config.reconnectDelay * Math.pow(2, this.reconnectAttempt);
    const jitter = Math.random() * 1000;
    const delay = Math.min(baseDelay + jitter, this.config.maxReconnectDelay);

    this.reconnectAttempt++;

    if (import.meta.env.DEV) {
      console.log(`🔌 SSEClient: Reconnecting in ${Math.round(delay)}ms (attempt ${this.reconnectAttempt}/${this.config.maxReconnectAttempts})`);
    }

    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (!this.isShuttingDown) {
        this.establishConnection();
      }
    }, delay);
  }

  // ==========================================================================
  // Network Event Handlers
  // ==========================================================================

  private handleOnline = (): void => {
    if (import.meta.env.DEV) {
      console.log('🔌 SSEClient: Network online, attempting to reconnect...');
    }

    // Reset reconnect attempts on network recovery
    this.reconnectAttempt = 0;

    // Reconnect if not already connected
    if (this.connectionState !== 'connected' && !this.isShuttingDown) {
      this.establishConnection();
    }
  };

  private handleOffline = (): void => {
    if (import.meta.env.DEV) {
      console.log('🔌 SSEClient: Network offline');
    }

    this.updateConnectionState('error', new Error('Network offline'));
  };

  // ==========================================================================
  // Heartbeat Monitoring
  // ==========================================================================

  private startHeartbeatMonitor(): void {
    this.stopHeartbeatMonitor();

    this.heartbeatTimer = setInterval(() => {
      if (!this.lastHeartbeat) {
        this.lastHeartbeat = new Date();
        return;
      }

      const timeSinceLastHeartbeat = Date.now() - this.lastHeartbeat.getTime();

      if (timeSinceLastHeartbeat > this.config.heartbeatTimeout) {
        if (import.meta.env.DEV) {
          console.warn('🔌 SSEClient: Heartbeat timeout, reconnecting...');
        }

        // Force reconnection
        this.disconnect();
        this.isShuttingDown = false;
        this.connect();
      }
    }, 10000); // Check every 10 seconds
  }

  private stopHeartbeatMonitor(): void {
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }
  }

  // ==========================================================================
  // State Management
  // ==========================================================================

  private updateConnectionState(state: ConnectionState, error?: Error): void {
    this.connectionState = state;

    if (import.meta.env.DEV) {
      console.log('🔌 SSEClient: State changed to:', state, error ? `(${error.message})` : '');
    }

    // Notify handlers (use Array.from to avoid issues with Set mutation during iteration)
    const handlers = Array.from(this.stateHandlers);
    for (const handler of handlers) {
      try {
        handler(state, error);
      } catch (err) {
        console.error('🔌 SSEClient: State handler error:', err);
      }
    }
  }

  // ==========================================================================
  // Cleanup
  // ==========================================================================

  private clearAllTimers(): void {
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }

    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }

    if (this.connectionTimeoutTimer) {
      clearTimeout(this.connectionTimeoutTimer);
      this.connectionTimeoutTimer = null;
    }
  }
}

// ============================================================================
// Singleton Instance
// ============================================================================

export const sseClient = new SSEClient();

// Clean up on page unload and pagehide (covers bfcache on mobile)
if (typeof window !== 'undefined') {
  const cleanup = () => {
    try { sseClient.destroy(); } catch {}
  };
  window.addEventListener('beforeunload', cleanup);
  window.addEventListener('pagehide', cleanup);
}
