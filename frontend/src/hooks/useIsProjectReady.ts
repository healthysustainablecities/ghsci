import { useMemo } from 'react';
import { useGetActiveProjectEndpointApiV1ProjectsActiveGet } from '../generated/api';
import { useProjectTransition } from './useProjectTransition';

/**
 * Single boolean for UI readiness related to active project state.
 * Returns true when we are not in a project transition and
 * the active-project query is not actively loading/fetching.
 */
export function useIsProjectReady(): boolean {
  const { isTransitioning } = useProjectTransition();
  const { isLoading, isFetching } = useGetActiveProjectEndpointApiV1ProjectsActiveGet();

  return useMemo(() => {
    if (isTransitioning) return false;
    if (isLoading || isFetching) return false;
    return true;
  }, [isTransitioning, isLoading, isFetching]);
}
