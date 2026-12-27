// TanStack Query factory for the Analysis page's results map: the bounded
// distribution of a computed indicator result_set, which classifies the map and
// draws its legend. The per-feature values themselves ride the map's value-raster
// tiles, so the browser never downloads them whole.
import { browser } from '$app/env';
import { createQuery } from '@tanstack/svelte-query';
import { queryKeys } from '#lib/api/queryKeys.js';
import {
	fetchValueClasses,
	fetchValueSummary,
	type ClassCounts,
	type ValueSummary
} from '#lib/api/valuesTransport.js';

// A hung read must eventually enter normal failure and retry handling.
function readSignal(caller: AbortSignal) {
	return AbortSignal.any([caller, AbortSignal.timeout(10_000)]);
}

/** One result_set's distribution. Gated on a non-null `resultSetId` so an
 *  unselected/uncomputed metric never fetches. */
export function resultSummaryQuery(
	projectId: () => string,
	resultSetId: () => string | null,
	/** The display floor the map hides below, so the legend classifies exactly
	 *  the values it paints. */
	minimum: () => number | null
) {
	return createQuery(() => ({
		queryKey: queryKeys.resultSummary(projectId(), resultSetId(), minimum()),
		enabled: browser && !!projectId() && !!resultSetId(),
		// The rows are immutable, but the endpoint filters them through the current
		// reporting-region generation, so the representation must revalidate.
		staleTime: 30_000,
		// ~1 KiB each, so safe to retain for navigation.
		gcTime: 60 * 60_000,
		queryFn: ({ signal }): Promise<ValueSummary> =>
			fetchValueSummary(projectId(), resultSetId() as string, minimum(), readSignal(signal))
	}));
}

/** The legend's cells and people per class, for the breaks the map is classed
 *  with. Gated on a result set: a degenerate scale still has its one class. */
export function resultClassesQuery(
	projectId: () => string,
	resultSetId: () => string | null,
	breaks: () => readonly number[],
	minimum: () => number | null
) {
	return createQuery(() => ({
		queryKey: queryKeys.resultClasses(projectId(), resultSetId(), breaks(), minimum()),
		enabled: browser && !!projectId() && !!resultSetId(),
		// The summary's freshness: the same rows through the same reporting region.
		staleTime: 30_000,
		gcTime: 60 * 60_000,
		queryFn: ({ signal }): Promise<ClassCounts> =>
			fetchValueClasses(
				projectId(),
				resultSetId() as string,
				breaks(),
				minimum(),
				readSignal(signal)
			)
	}));
}
