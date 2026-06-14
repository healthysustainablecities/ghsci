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

/** The project's indicator catalog joined with computed status. The backend
 *  409s (`pipeline_running`) while any run holds the project DB — the page
 *  retries via invalidation once the run is terminal, so no polling here. */
export function projectIndicatorsQuery(projectId: () => string) {
	return createQuery(() => ({
		queryKey: ['project-indicators', projectId()],
		enabled: browser && !!projectId(),
		staleTime: 30_000,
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
