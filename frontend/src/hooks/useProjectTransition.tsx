import { useContext } from 'react';
import { ProjectTransitionContext, type ProjectTransitionContextValue } from '../contexts/ProjectTransitionContext';

export function useProjectTransition(): ProjectTransitionContextValue {
  const ctx = useContext(ProjectTransitionContext);
  if (!ctx) throw new Error('useProjectTransition must be used within ProjectTransitionProvider');
  return ctx;
}
