// TanStack Query factories for the Indicators page: the catalog + computed
// status listing, and the explicit "Compute indicators" trigger. Indicator
// computation is a separate pipeline from data ingestion — the Explore map
// auto-builds layers (ingest-only apply); indicators run only on demand here.
import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { queryKeys } from '$lib/api/queryKeys';
import { unwrap } from '$lib/api/submit';
import type { components } from '$lib/api/schema';

export type IndicatorListItem = components['schemas']['IndicatorListItem'];
export type IndicatorList = components['schemas']['IndicatorListResponse'];

/** A computed indicator the Results view can paint on the map: numeric, at the one
 *  map grain. Backs the nav gate via {@link hasViewableResults}, so "Results is
 *  available" can never disagree with "Results has something to paint".
 *
 *  `sample_point` was admitted here while points were paintable. It is not a portal
 *  grain any more — sample-point results are compute intermediates — and leaving it
 *  would enable the view for a project whose only results cannot be shown. */
export function isRenderableResultItem(it: IndicatorListItem): boolean {
	return it.computed && it.value_type === 'numeric' && it.result_grain === 'grid_cell';
}

/** A computed numeric indicator the Results view can SHOW at a portal grain: the
 *  map surface plus `region`, which is a city figure in the City summary rather than
 *  a choropleth. Broader than {@link isRenderableResultItem} (map only) — that is the
 *  nav gate, this resolves both slots of a metric. */
export function isViewableResultItem(it: IndicatorListItem): boolean {
	return (
		it.computed &&
		it.value_type === 'numeric' &&
		(it.result_grain === 'grid_cell' || it.result_grain === 'region')
	);
}

/** True when the project has at least one renderable result → the Results view has
 *  content (and its nav entry should be enabled). */
export function hasViewableResults(items: readonly IndicatorListItem[]): boolean {
	return items.some(isRenderableResultItem);
}

/** Shape of the POST …/indicators/run 202 body. Typed manually because the
 *  route returns a raw Response (idempotent-replay paths), which keeps the
 *  model out of the generated OpenAPI components — same situation as apply. */
export type IndicatorRun = {
	project_id: string;
	snapshot_id: string;
	run_id: string;
	status: string;
	indicator_count: number;
};

/** The project's indicator catalog joined with computed status — the single
 *  authoritative "which indicators are computed" read-model, shared by the
 *  Analysis rail's catalog panel and the onboarding signals (same query key → one
 *  cache entry).
 *
 *  `staleTime: Infinity` so a fetch while a run holds the DB (computed reads
 *  false) can't clobber the last-known state.
 *
 *  It does NOT poll during a compute, deliberately. It used to, at 1.5 s, to track
 *  committed result sets live — but this listing is a per-slug frontier, not the
 *  published phase output, so watching it meant rows flipping one at a time, the
 *  computed ratio ticking, and a selected metric's values changing under the user
 *  mid-run. Nothing consumes a half-replaced generation any more (see
 *  `resultsSettled`), so there is nothing to poll FOR: the Analysis page
 *  invalidates this key when the workflow reaches a terminal state. */
export function projectIndicatorsQuery(projectId: () => string) {
	return createQuery(() => ({
		queryKey: queryKeys.projectIndicators(projectId()),
		enabled: browser && !!projectId(),
		staleTime: Infinity,
		retry: false,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/indicators', {
					params: { path: { project_id: projectId() } }
				})
			) as IndicatorList
	}));
}
