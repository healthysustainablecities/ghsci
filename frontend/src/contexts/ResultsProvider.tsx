import { useQueryClient } from '@tanstack/react-query';
import React, { createContext, useContext, useEffect, useMemo } from 'react';
import { useResultsData } from '../components/results/hooks/useResultsData';
import type { ResultItem } from '../generated/api';
import { useActiveProjectName } from '../hooks/useActiveProjectName';
import { useProjectTransition } from '../hooks/useProjectTransition';

interface ResultsContextValue {
  results: ResultItem[];
  allResults: ResultItem[];
  isInitialLoading: boolean;
  isRefreshing: boolean;
  error: Error | null;
  refetch: () => void;
}

export const ResultsContext = createContext<ResultsContextValue | null>(null);

export function useResultsContext(): ResultsContextValue {
  const ctx = useContext(ResultsContext);
  if (!ctx) throw new Error('useResultsContext must be used within ResultsProvider');
  return ctx;
}

export function ResultsProvider({ taskId, children }: { taskId?: string | null; children: React.ReactNode }) {
  const projectName = useActiveProjectName();
  const { isTransitioning } = useProjectTransition();
  const queryClient = useQueryClient();

  const { results, allResults, isLoading, error, refetch } = useResultsData({ jobId: taskId ?? undefined, refetchInterval: 60_000 });

  // Consider initial loading as: no data yet and loading in-flight
  const isInitialLoading = !!projectName && !isTransitioning && isLoading && allResults.length === 0;
  const isRefreshing = !!projectName && !isTransitioning && isLoading && allResults.length > 0;

  // Hygiene on project changes: cancel and remove results queries to avoid late updates
  useEffect(() => {
    if (!projectName) return;
    return () => {
      try {
        queryClient.cancelQueries({ queryKey: ['results'] });
        queryClient.removeQueries({ queryKey: ['results'] });
      } catch {
        // ignore
      }
    };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectName]);

  const value = useMemo<ResultsContextValue>(() => ({
    results,
    allResults,
    isInitialLoading,
    isRefreshing,
    error,
    refetch,
  }), [results, allResults, isInitialLoading, isRefreshing, error, refetch]);

  return <ResultsContext.Provider value={value}>{children}</ResultsContext.Provider>;
}
