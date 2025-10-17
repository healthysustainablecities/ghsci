import { useEffect, useMemo } from 'react';
import { sseClient } from '../lib/sseClient';

interface UseTasksSSEOptions {
  enabled: boolean;
}

export function useTasksSSE({ enabled }: UseTasksSSEOptions) {
  const shouldEnable = useMemo(() => !!enabled, [enabled]);

  useEffect(() => {
    if (!shouldEnable) {
      sseClient.disconnect();
      return;
    }
    if (!sseClient.isConnected()) {
      sseClient.connect().catch(err => console.error('SSE connect failed', err));
    }
  }, [shouldEnable]);
}
