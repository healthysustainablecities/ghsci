// TanStack Query factory for the Results explorer: the per-feature numeric values
// of a computed indicator result_set. The catalog/status listing lives in
// `indicators.ts`; this is the one call that returns the actual numbers, which the
// page joins onto the grain's tiled geometry by feature id to paint a
// choropleth + chart. Fetched as the binary columns transport (valuesTransport.ts),
// not JSON: at metro scale the JSON map's uuid keys alone are several MB per
// metric switch, and JSON cannot carry NaN.
import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { queryKeys } from '$lib/api/queryKeys';
import { fetchValueColumns, type ValueColumns } from '$lib/api/valuesTransport';

export type { ValueColumns };

/** One result_set's per-feature values, as canonical-order columns.
 *  Gated on a non-null `resultSetId` so an unselected/uncomputed metric never fetches. */
export function resultValuesQuery(
	projectId: () => string,
	resultSetId: () => string | null,
	/** Whether the caller needs the feature-id sidecar. False for a metric baked
	 *  into the tiles (the map paints from the tile, nothing is joined by id) and
	 *  for the single-row city figure. */
	withIds: () => boolean
) {
	return createQuery(() => ({
		queryKey: queryKeys.resultValues(projectId(), resultSetId(), withIds()),
		enabled: browser && !!projectId() && !!resultSetId(),
		// The rows are immutable, but the endpoint filters them through the current
		// reporting-region generation, so the representation must revalidate.
		staleTime: 30_000,
		// `staleTime: Infinity` with the default 5-minute `gcTime` contradicts itself:
		// the bytes are declared eternally fresh and then evicted, so switching back to
		// a metric after a short detour refetches it. Bounded rather than Infinity —
		// a session accumulates one entry per metric viewed.
		gcTime: 60 * 60_000,
		queryFn: (): Promise<ValueColumns> =>
			fetchValueColumns(projectId(), resultSetId() as string, withIds())
	}));
}
