import { useCallback } from 'react';
import type { ParsedJobEvent } from '../lib/eventSourceManager';
import { eventSourceManager } from '../lib/eventSourceManager';

/**
 * Specialized hook for job updates - simplified to replicate Python demo
 */
export function useJobUpdates(jobIds: string[] = []) {
  const subscribeToJob = useCallback((jobId: string, handler: (event: ParsedJobEvent) => void) => {
    // Connect to SSE with this specific job
    eventSourceManager.connect([jobId]);

    const unsubscribe = eventSourceManager.subscribe(jobId, (rawEvent) => {
      try {
        const parsedData = JSON.parse(rawEvent.data);
        const event: ParsedJobEvent = {
          type: rawEvent.event,
          job_id: parsedData.job_id,
          data: parsedData.data || {}
        };
        handler(event);
      } catch (error) {
        console.error('SSE parse error:', error);
      }
    });

    return unsubscribe;
  }, []);

  return { subscribeToJob };
}
