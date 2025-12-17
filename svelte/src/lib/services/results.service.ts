import { api } from '$lib/api/client';
import type { components } from '$lib/types/api';

type ResultItem = components['schemas']['ResultItem'];

/**
 * Fetch latest results from API
 */
export async function fetchResults(options?: {
  indicatorId?: string | null;
  limitPerIndicator?: number;
}): Promise<{ data: ResultItem[]; error: string | null }> {
  try {
    const response = await api.GET('/api/v1/results/latest', {
      params: {
        query: {
          indicator_id: options?.indicatorId ?? null,
          limit_per_indicator: options?.limitPerIndicator ?? 1
        }
      }
    });

    if (response.error) {
      return { data: [], error: response.error.message || 'Failed to fetch results' };
    }

    return { data: response.data || [], error: null };
  } catch (err) {
    return { data: [], error: err instanceof Error ? err.message : 'Unknown error' };
  }
}
