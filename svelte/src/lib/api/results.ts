// TanStack Query factory for the Results explorer: the per-feature numeric values
// of a computed indicator result_set. The catalog/status listing lives in
// `indicators.ts`; this is the one call that returns the actual numbers, which the
// page joins onto the layer GeoJSON by feature id to paint a choropleth + chart.
import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { queryKeys } from '$lib/api/queryKeys';
import { unwrap } from '$lib/api/submit';
import type { components } from '$lib/api/schema';

export type IndicatorValues = components['schemas']['IndicatorValuesResponse'];

/** One result_set's per-feature values. `staleTime: Infinity` — a succeeded
 *  result_set is immutable (its input_fingerprint pins its inputs), so the bytes
 *  never change until a recompute mints a new result_set id (new query key).
 *  Gated on a non-null `resultSetId` so an unselected/uncomputed metric never fetches. */
export function resultValuesQuery(projectId: () => string, resultSetId: () => string | null) {
	return createQuery(() => ({
		queryKey: queryKeys.resultValues(projectId(), resultSetId()),
		enabled: browser && !!projectId() && !!resultSetId(),
		// The rows are immutable, but the endpoint filters them through the current
		// reporting-region generation, so the representation must revalidate.
		staleTime: 30_000,
		// `staleTime: Infinity` with the default 5-minute `gcTime` contradicts itself:
		// the bytes are declared eternally fresh and then evicted, so switching back to
		// a metric after a short detour refetches it. Bounded rather than Infinity —
		// a session accumulates one entry per metric viewed.
		gcTime: 60 * 60_000,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/indicator-results/{result_set_id}/values', {
					params: {
						path: { project_id: projectId(), result_set_id: resultSetId() as string }
					}
				})
			) as IndicatorValues
	}));
}
