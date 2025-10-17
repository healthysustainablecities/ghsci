import { createContext } from 'react';

export interface ProjectTransitionContextValue {
  isTransitioning: boolean;
  label?: string;
  progress?: number; // 0..100
  setProgress?: (value: number | undefined) => void;
  withProjectTransition: <T>(label: string, fn: () => Promise<T>) => Promise<T>;
}

export const ProjectTransitionContext = createContext<ProjectTransitionContextValue | undefined>(undefined);
