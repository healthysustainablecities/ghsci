// TanStack Query factory for the Results explorer: the per-feature numeric values
// of a computed indicator result_set. The catalog/status listing lives in
// `indicators.ts`; this is the one call that returns the actual numbers, which the
// page joins onto the grain's tiled geometry by feature id to paint a
// choropleth + chart. Fetched as the binary columns transport (valuesTransport.ts),
// not JSON: at metro scale the JSON map's uuid keys alone are several MB per
// metric switch, and JSON cannot carry NaN.
import { browser } from '$app/env';
import { createQuery } from '@tanstack/svelte-query';
import { queryKeys } from '#lib/api/queryKeys.js';
import {
	fetchValueColumns,
	fetchValueSummary,
	type ValueColumns,
	type ValueSummary
} from '#lib/api/valuesTransport.js';

export type { ValueColumns, ValueSummary };
export type ResultValues = ValueColumns | ValueSummary;

/** One result_set's per-feature values, as canonical-order columns.
 *  Gated on a non-null `resultSetId` so an unselected/uncomputed metric never fetches. */
export function resultValuesQuery(
	projectId: () => string,
	resultSetId: () => string | null,
	/** Whether the caller needs the feature-id sidecar: only to join values onto
	 *  the tiles by id. False for a metric baked into the tiles, for a grid too
	 *  big to join, and for the single-row city figure. */
	withIds: () => boolean,
	mode: () => 'columns' | 'summary' = () => 'columns',
	minimum: () => number | null = () => null
) {
	return createQuery(() => ({
		queryKey: queryKeys.resultValues(projectId(), resultSetId(), mode(), withIds(), minimum()),
		enabled: browser && !!projectId() && !!resultSetId(),
		// The rows are immutable, but the endpoint filters them through the current
		// reporting-region generation, so the representation must revalidate.
		staleTime: 30_000,
		// Summaries are ~1 KiB and safe to retain for navigation. Dynamic full columns
		// scale with the city, so expire inactive entries promptly instead of retaining
		// one large Float64Array per metric for the whole tab session.
		gcTime: mode() === 'summary' ? 60 * 60_000 : 2 * 60_000,
		queryFn: ({ signal }): Promise<ResultValues> =>
			mode() === 'summary'
				? fetchValueSummary(projectId(), resultSetId() as string, minimum(), signal)
				: fetchValueColumns(projectId(), resultSetId() as string, withIds(), signal)
	}));
}
