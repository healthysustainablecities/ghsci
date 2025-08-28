import { fetchEventSource } from '@microsoft/fetch-event-source';

// Use default API base URL - can be overridden via config
const DEFAULT_API_BASE_URL = 'http://localhost:8000';

/**
 * Types for SSE events and job updates
 */
export interface JobEventData {
  job_id: string;
  event: string;
  data: Record<string, unknown>;
  timestamp: string;
}

export interface ParsedJobEvent {
  jobId: string;
  eventType: string;
  data: Record<string, unknown>;
  timestamp: Date;
}

export type JobUpdateCallback = (event: ParsedJobEvent) => void;

export type ConnectionState = 'disconnected' | 'connecting' | 'connected' | 'error';

export interface SSEConfig {
  baseUrl: string;
  retryDelay: number;
  maxRetries: number;
}

/**
 * SSE Manager using @microsoft/fetch-event-source for better reliability
 */
export class EventSourceManager {
  private abortController: AbortController | null = null;
  private config: SSEConfig;
  private connectionState: ConnectionState = 'disconnected';

  private isConnecting = false;

  // Event handlers
  private eventHandlers = new Set<JobUpdateCallback>();
  private connectionHandlers = new Set<(state: ConnectionState, error?: Error) => void>();

  constructor(config: Partial<SSEConfig> = {}) {
    this.config = {
      baseUrl: DEFAULT_API_BASE_URL,
      retryDelay: 5000,
      maxRetries: 5,
      ...config
    };
  }

  /**
   * Connect to SSE stream with job filtering using fetchEventSource
   */
  async connect(jobIds: string[] = []): Promise<void> {
    if (this.isConnecting) return;
    
    if (this.abortController) {
      this.disconnect();
    }

    // Allow empty array to subscribe to all jobs
    if (jobIds.length === 0) {
      console.log('🔌 EventSourceManager: Connecting to all jobs (empty jobIds array)');
    }

    this.isConnecting = true;
    this.updateConnectionState('connecting');

    const jobFilter = jobIds.length === 0 ? 'all' : jobIds.join(',');
    const baseUrl = this.config.baseUrl.replace(/\/api\/v1\/?$/, '');
    const url = `${baseUrl}/api/v1/sse/jobs/stream?job_id=${jobFilter}&last_event_id=0`;
    
    console.log('🔌 EventSourceManager: jobIds:', jobIds);
    console.log('🔌 EventSourceManager: jobFilter:', jobFilter);
    console.log('🔌 EventSourceManager: baseUrl:', baseUrl);
    console.log('🔌 EventSourceManager: Final URL:', url);

    try {
      console.log('🔌 EventSourceManager: Creating AbortController...');
      const abortController = new AbortController();
      this.abortController = abortController;

      console.log('🔌 EventSourceManager: Calling fetchEventSource with URL:', url);
      
      // Store reference to 'this' for use in callbacks
      // eslint-disable-next-line @typescript-eslint/no-this-alias
      const self = this;

      console.log('🔌 EventSourceManager: About to call fetchEventSource...');
      
      // Add a timeout to prevent hanging
      const timeoutId = setTimeout(() => {
        console.log('🔌 EventSourceManager: Connection timeout after 10 seconds');
        abortController.abort();
      }, 10000);
      
      try {
        await fetchEventSource(url, {
          method: 'GET',
          headers: {
            'Accept': 'text/event-stream',
            'Cache-Control': 'no-cache',
          },
          signal: abortController.signal,
          onopen: async () => {
            console.log('🔌 EventSourceManager: Connection opened successfully!');
            clearTimeout(timeoutId);
            // Connection opened successfully
            self.updateConnectionState('connected');
          },
          onmessage: (event) => {
            console.log('🔌 EventSourceManager: Message received:', event);
            // Handle incoming messages
            self.handleEvent(event);
          },
          onerror: (err) => {
            console.log('🔌 EventSourceManager: Error occurred:', err);
            clearTimeout(timeoutId);
            // Handle connection errors
            self.updateConnectionState('error', err);
          },
          onclose: () => {
            console.log('🔌 EventSourceManager: Connection closed');
            clearTimeout(timeoutId);
            // Connection closed
            self.updateConnectionState('disconnected');
          }
        });
        
        console.log('🔌 EventSourceManager: fetchEventSource completed');
      } finally {
        clearTimeout(timeoutId);
      }
    } catch (error) {
      console.error('🔌 EventSourceManager: fetchEventSource failed with error:', error);
      this.updateConnectionState('error', error as Error);
    } finally {
      console.log('🔌 EventSourceManager: Finally block - setting isConnecting to false');
      this.isConnecting = false;
    }
  }

  /**
   * Disconnect from SSE stream
   */
  disconnect(): void {
    if (this.abortController) {
      this.abortController.abort();
      this.abortController = null;
    }
    this.updateConnectionState('disconnected');
    this.isConnecting = false;
  }

  /**
   * Subscribe to job events
   */
  subscribe(handler: JobUpdateCallback): () => void {
    this.eventHandlers.add(handler);
    
    // Return unsubscribe function
    return () => {
      this.eventHandlers.delete(handler);
    };
  }

  /**
   * Subscribe to connection state changes
   */
  onConnectionChange(handler: (state: ConnectionState, error?: Error) => void): () => void {
    this.connectionHandlers.add(handler);
    
    // Return unsubscribe function
    return () => {
      this.connectionHandlers.delete(handler);
    };
  }

  /**
   * Handle incoming SSE events
   */
  private handleEvent(event: { data: string; id?: string }): void {
    try {
      const eventData = JSON.parse(event.data);
      
      const parsedEvent: ParsedJobEvent = {
        jobId: eventData.job_id || event.id || '',
        eventType: eventData.event || 'message',
        data: eventData.data || {},
        timestamp: new Date()
      };

      // Notify all event handlers
      this.eventHandlers.forEach(handler => {
        handler(parsedEvent);
      });
    } catch (error) {
      console.error('Failed to parse SSE event:', error);
    }
  }

  /**
   * Update connection state and notify handlers
   */
  private updateConnectionState(state: ConnectionState, error?: Error): void {
    this.connectionState = state;
    this.connectionHandlers.forEach(handler => {
      handler(state, error);
    });
  }

  /**
   * Get current connection state
   */
  getConnectionState(): ConnectionState {
    return this.connectionState;
  }

  /**
   * Check if currently connected
   */
  isConnected(): boolean {
    return this.connectionState === 'connected';
  }
}

// Export a singleton instance
export const eventSourceManager = new EventSourceManager();
