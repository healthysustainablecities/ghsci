import React, { useCallback, useMemo, useState } from 'react';
import { ProjectTransitionContext, type ProjectTransitionContextValue } from './ProjectTransitionContext';

export function ProjectTransitionProvider({ children }: { children: React.ReactNode }) {
  const [isTransitioning, setIsTransitioning] = useState(false);
  const [label, setLabel] = useState<string | undefined>(undefined);
  const [progress, setProgressState] = useState<number | undefined>(undefined);

  const setProgress = useCallback((value: number | undefined) => {
    setProgressState(value);
  }, []);

  const withProjectTransition = useCallback(async <T, >(lbl: string, fn: () => Promise<T>) => {
    if (isTransitioning) {
      return await fn();
    }
    setIsTransitioning(true);
    setLabel(lbl);
    setProgressState(undefined);
    try {
      const result = await fn();
      return result;
    } finally {
      setProgressState(undefined);
      setLabel(undefined);
      setIsTransitioning(false);
    }
  }, [isTransitioning]);

  const value = useMemo<ProjectTransitionContextValue>(() => ({
    isTransitioning,
    label,
    progress,
    setProgress,
    withProjectTransition,
  }), [isTransitioning, label, progress, setProgress, withProjectTransition]);

  return (
    <ProjectTransitionContext.Provider value={value}>
      {children}
    </ProjectTransitionContext.Provider>
  );
}
