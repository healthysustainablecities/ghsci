// TanStack Query factories for the Indicators page: the catalog + computed
// status listing, and the explicit "Compute indicators" trigger. Indicator
// computation is a separate pipeline from data ingestion — the Explore map
// auto-builds layers (ingest-only apply); indicators run only on demand here.
import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { queryKeys } from '$lib/api/queryKeys';
import { unwrap } from '$lib/api/submit';
import { activeRun } from '$lib/stores/activeRun.svelte';
import type { components } from '$lib/api/schema';

export type IndicatorListItem = components['schemas']['IndicatorListItem'];
export type IndicatorList = components['schemas']['IndicatorListResponse'];

/** A computed indicator the Results view can paint on the map: numeric and
 *  per-feature (grid_cell or sample_point). Region-grain means / non-numeric
 *  indicators aren't map-renderable yet. Single source of truth shared by the
 *  Results page's picker list and the top-bar nav gate, so "Results is available"
 *  can never disagree with "Results has something to show". */
export function isRenderableResultItem(it: IndicatorListItem): boolean {
	return (
		it.computed &&
		it.value_type === 'numeric' &&
		(it.result_grain === 'grid_cell' || it.result_grain === 'sample_point')
	);
}

/** A computed numeric indicator the Results view can SHOW at some grain — the
 *  map-renderable grains plus `region` (a city value shown as a KPI, not a
 *  choropleth). Broader than {@link isRenderableResultItem} (map-only); used to
 *  build the metric families' grain options so a family's region grain is offered
 *  in the grain selector. */
export function isViewableResultItem(it: IndicatorListItem): boolean {
	return (
		it.computed &&
		it.value_type === 'numeric' &&
		(it.result_grain === 'grid_cell' ||
			it.result_grain === 'sample_point' ||
			it.result_grain === 'region')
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
 *  Indicators page (bar + family headers + per-row badges) and the global run
 *  badge (same query key → one cache entry).
 *
 *  `staleTime: Infinity` so a fetch while an APPLY holds the DB (computed reads
 *  false) can't clobber the last-known state. But while an in-process
 *  `indicator_computation`/`report_generation` run is in flight the per-project DB is readable
 *  via MVCC, so we POLL (`refetchInterval`) to track committed result-sets live —
 *  this is the authoritative progress source (replacing the lossy SSE task tally).
 *  The reactive options thunk re-runs when `activeRun.running`/`kind` change, so
 *  polling starts/stops automatically with the run. */
export function projectIndicatorsQuery(projectId: () => string) {
	return createQuery(() => {
		const computeRunning =
			activeRun.running &&
			(activeRun.kind === 'indicator_computation' || activeRun.kind === 'report_generation');
		return {
			queryKey: queryKeys.projectIndicators(projectId()),
			enabled: browser && !!projectId(),
			staleTime: Infinity,
			// Live-poll only during an in-process compute (MVCC-readable); never during
			// an apply (DB locked → would clobber computed with false).
			refetchInterval: computeRunning ? 1500 : (false as const),
			retry: false,
			queryFn: async () =>
				unwrap(
					await api.GET('/api/v1/projects/{project_id}/indicators', {
						params: { path: { project_id: projectId() } }
					})
				) as IndicatorList
		};
	});
}

/** Launch the `indicator_computation` run. Returns the raw response so callers can
 *  branch on 409 `ingest_required` / 422 `no_schedulable_indicators`. */
export async function triggerIndicatorRun(projectId: string) {
	return api.POST('/api/v1/projects/{project_id}/indicators/run', {
		params: { path: { project_id: projectId } }
	});
}
