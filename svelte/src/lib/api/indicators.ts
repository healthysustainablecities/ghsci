// TanStack Query factories for the Indicators page: the catalog + computed
// status listing, and the explicit "Compute indicators" trigger. Indicator
// computation is a separate pipeline from data ingestion — the Explore map
// auto-builds layers (ingest-only apply); indicators run only on demand here.
import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { unwrap } from '$lib/api/submit';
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

/** The project's indicator catalog joined with computed status. The catalog is
 *  the in-process registry (always readable, even mid-run); computed status is
 *  effectively immutable until a run finishes, so cache it and let the app-shell
 *  completion bridge invalidate `['project-indicators', pid]` on run terminal.
 *  `staleTime: Infinity` so a fetch during a run (computed status momentarily
 *  unknown while the DB is locked) can't clobber the last-known computed state
 *  the Results page is still rendering. */
export function projectIndicatorsQuery(projectId: () => string) {
	return createQuery(() => ({
		queryKey: ['project-indicators', projectId()],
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

/** Launch the `indicator_only` run. Returns the raw response so callers can
 *  branch on 409 `ingest_required` / 422 `no_schedulable_indicators`. */
export async function triggerIndicatorRun(projectId: string) {
	return api.POST('/api/v1/projects/{project_id}/indicators/run', {
		params: { path: { project_id: projectId } }
	});
}
