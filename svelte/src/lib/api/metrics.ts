// The portal metric catalog, from `/api/v1/catalog/metrics`.
//
// One entry per conceptual indicator, already narrowed to the grains the portal
// shows and already carrying its reader-facing copy: `grid_cell` paints the
// choropleth, `region` is the city figure. Sample-point results and the distance
// producers are compute intermediates and never appear here.
//
// Items arrive sorted by topic then label, so render in array order — the display
// order is the backend's, and no ranking table here has to agree with it.
//
// The types are GENERATED from openapi.json (the route declares its response model),
// so a payload change the frontend has not absorbed is a type error rather than a
// runtime surprise. Do not hand-write this shape again.
import { browser } from '$app/env';
import { createQuery, keepPreviousData, queryOptions } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import type { components } from '#lib/api/schema.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';

export type PublishedMetric = components['schemas']['PublishedMetric'];
/** A published metric with this project's choice for it: `shown` (listed),
 *  `hidden` (computed, downloadable, not listed) or `off` (not computed). */
export type ProjectMetric = components['schemas']['ProjectMetric'];

/** The portal metric catalog. Contents change only on app release, but the client
 *  must not hold a stale shape longer than the server says it may: this matches the
 *  endpoint's own `Cache-Control: max-age=300`, so a revalidation is one cheap 304
 *  against the ETag and a deployed payload change reaches an open tab promptly. */
export function catalogMetricsQuery(enabled: () => boolean = () => true) {
	return createQuery(() => ({
		queryKey: queryKeys.catalogMetrics(),
		enabled: browser && enabled(),
		staleTime: 5 * 60_000,
		queryFn: async () => unwrap(await api.GET('/api/v1/catalog/metrics'))
	}));
}

/** `indicators.display` of a saved draft (`ProjectStore.lastSavedJson`), the part
 *  of it the project's metric list depends on. */
export function savedDisplay(savedJson: string): unknown {
	try {
		return JSON.parse(savedJson)?.indicators?.display ?? null;
	} catch {
		return null;
	}
}

export function projectMetricsOptions(projectId: string, display: unknown) {
	return queryOptions({
		queryKey: queryKeys.projectMetrics(projectId, display),
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/metrics', {
					params: { path: { project_id: projectId } }
				})
			)
	});
}

/** The published metrics with this project's choices resolved by the server, in
 *  the catalog's order. Every reader surface but Compare reads this list. */
export function projectMetricsQuery(
	input: () => { projectId: string; savedDisplay: unknown; enabled?: boolean }
) {
	return createQuery(() => ({
		...projectMetricsOptions(input().projectId, input().savedDisplay),
		enabled: browser && !!input().projectId && (input().enabled ?? true),
		placeholderData: keepPreviousData
	}));
}
