import type { QueryClient } from '@tanstack/react-query';

// Centralized invalidations after switching (open/close) a project
export async function invalidateAfterSwitch(queryClient: QueryClient): Promise<void> {
  await Promise.allSettled([
    queryClient.invalidateQueries({ queryKey: ['/api/v1/settings'] }),
    queryClient.invalidateQueries({ queryKey: ['/api/v1/projects/active'] }),
    queryClient.invalidateQueries({ queryKey: ['/api/v1/projects'] }),
    queryClient.invalidateQueries({ queryKey: ['/api/v1/projects/list'] }),
    queryClient.invalidateQueries({ queryKey: ['/api/v1/results'] }),
    queryClient.invalidateQueries({ queryKey: ['/api/v1/results/latest'] }),
    queryClient.invalidateQueries({ queryKey: ['/api/v1/results/all'] }),
    queryClient.invalidateQueries({ queryKey: ['/api/v1/jobs'] }),
    queryClient.invalidateQueries({ queryKey: ['/api/v1/jobs/logs'] }),
    queryClient.invalidateQueries({ queryKey: ['/api/v1/indicators'] }),
    queryClient.invalidateQueries({ queryKey: ['/api/v1/tiles/info'] }),
    queryClient.invalidateQueries({ queryKey: ['/api/v1/tiles/bounds'] }),
    // Add more keys here if needed (e.g., tiles/info/bounds caches)
  ]);
}
