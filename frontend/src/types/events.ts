/**
 * Event Type Definitions
 *
 * Discriminated unions for strict type safety in event handling
 */

/**
 * Task-related events from SSE
 */
export type TaskEvent =
  | {
      type: 'progress';
      taskId: string;
      data: {
        progress: number;
        step?: string;
        message?: string;
      };
      timestamp: string;
    }
  | {
      type: 'status';
      taskId: string;
      data: {
        step: string;
        message?: string;
        error?: string;
      };
      timestamp: string;
    }
  | {
      type: 'error';
      taskId: string;
      data: {
        error: string;
        message?: string;
      };
      timestamp: string;
    }
  | {
      type: 'complete';
      taskId: string;
      data: {
        outputs?: Record<string, string>;
        message?: string;
      };
      timestamp: string;
    }
  | {
      type: 'log';
      taskId: string;
      data: {
        level: 'debug' | 'info' | 'warning' | 'error';
        message: string;
        timestamp?: string;
      };
      timestamp: string;
    }
  | {
      type: 'heartbeat';
      taskId: string;
      data: {
        timestamp: string;
      };
      timestamp: string;
    };

/**
 * Event handler types
 */
export type TaskEventHandler = (event: TaskEvent) => void;
