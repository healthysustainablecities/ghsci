import { useContext, useMemo } from 'react';
import { getIndicatorIdFromPath, useResultsData } from '../components/results/hooks/useResultsData';
import { ResultsContext } from '../contexts/ResultsProvider';
import { useActiveProjectName } from './useActiveProjectName';

export interface ResultsBadges {
  indicatorCount: number;
}

/**
 * Compute UI badge state for the Results button: NEW chip and indicator count.
 * - NEW when there exists any result modified after the last seen timestamp.
 * - Count equals number of distinct indicator_id across latest results.
 */
export function useResultsBadges(): ResultsBadges {
  const projectName = useActiveProjectName();
  // Try provider first; if unavailable (e.g., TopAppBar), fall back to hook
  const ctx = useContext(ResultsContext);
  const results = ctx?.results ?? useResultsData({ refetchInterval: 60000 }).results;

  const indicatorCount = useMemo(() => {
    if (!projectName) {
      return 0;
    }

    // If no results, return 0
    if (!results || !Array.isArray(results) || results.length === 0) {
      if (import.meta.env.DEV) {
        console.log('[useResultsBadges] No results or empty array:', { results, isArray: Array.isArray(results) });
      }
      return 0;
    }

    const indicators = new Set<string>();
    let validResultsCount = 0;

    for (const r of results) {
      // Only process results that have valid data
      if (!r || typeof r !== 'object') {
        continue;
      }

      validResultsCount++;

      // Try to extract indicator ID from multiple sources
      let id = (r as any).indicator_id || (r as any).indicatorId || (r as any).indicator;

      // If not found in result properties, try to extract from path
      if (!id && (r as any).path) {
        id = getIndicatorIdFromPath((r as any).path);
      }

      // Add to set if we found a valid ID
      if (id && typeof id === 'string' && id.length > 0 && id !== 'null' && id !== 'undefined') {
        indicators.add(id);
      }
    }

    const count = indicators.size;

    // Enhanced debug logging
    if (import.meta.env.DEV) {
      console.log('[useResultsBadges] Debug:', {
        project: projectName,
        resultsCount: results.length,
        validResultsCount,
        results: results.map(r => ({
          id: r?.id,
          indicator_id: (r as any)?.indicator_id,
          indicatorId: (r as any)?.indicatorId,
          indicator: (r as any)?.indicator,
          path: (r as any)?.path,
          extractedId: getIndicatorIdFromPath((r as any)?.path || ''),
        })),
        indicators: Array.from(indicators),
        count,
      });
    }

    return count;
  }, [projectName, results]);

  return { indicatorCount };
}
