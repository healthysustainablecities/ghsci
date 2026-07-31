import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { queryKeys } from '$lib/api/queryKeys';
import { unwrap } from '$lib/api/submit';
import { hasViewableResults, type IndicatorListItem } from '$lib/api/indicators';
import { activeRun } from '$lib/stores/activeRun.svelte';
import type { components } from '$lib/api/schema';

// Generated from the backend Pydantic models (openapi-typescript) instead of
// hand-typed mirrors, so the frontend types can't drift from the API contract.
export type AnalysisState = components['schemas']['AnalysisState'];
export type AnalysisComponentState = components['schemas']['AnalysisComponentState'];
export type AnalysisRunResponse = components['schemas']['AnalysisRunResponse'];
export type AnalysisStatus = AnalysisState['overall_status'];

export function analysisStateQuery(projectId: () => string) {
	return createQuery(() => ({
		queryKey: queryKeys.analysisState(projectId()),
		enabled: browser && !!projectId(),
		staleTime: 15_000,
		refetchInterval: activeRun.running ? 1500 : false,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/analysis/state', {
					params: { path: { project_id: projectId() } }
				})
			)
	}));
}

/** Reconcile the project toward `current`: launch the single next run needed
 *  (ingest if map layers are stale, else compute indicators). The server owns the
 *  ingest→indicator dependency rule; the client just tracks the returned run and
 *  re-invokes after a successful completion until `state.overall_status` is
 *  `current`. */
export async function reconcileAnalysis(projectId: string, config: unknown) {
	return api.POST('/api/v1/projects/{project_id}/analysis/run', {
		params: { path: { project_id: projectId } },
		body: config as never
	});
}

export function analysisNeedsUpdate(state: AnalysisState | null | undefined): boolean {
	return !!state && state.overall_status !== 'current' && state.overall_status !== 'running';
}

/** Whether there is anything to show at all — INCLUDING results computed under
 *  settings that have since changed.
 *
 *  This used to be one predicate, `resultsViewable`, that required the results to
 *  be *current*. Everything downstream then treated "out of date" as "absent":
 *  the nav entry locked, the route bounced to /indicators, and the catalog
 *  re-rendered every row as uncomputed. A settings edit therefore read as "my
 *  previous work disappeared", which for a scientific tool — where the whole
 *  point is comparing a before and an after — is the wrong default.
 *
 *  The `!== 'missing'` term is not redundant with `hasViewableResults`: the
 *  Maintenance "Delete indicator results" action wipes the stored sets while
 *  leaving the succeeded run rows behind, and only the server-side verdict can
 *  see that. Single definition shared by the nav, the Dashboard and the route. */
export function resultsExist(
	items: readonly IndicatorListItem[],
	state: AnalysisState | null | undefined
): boolean {
	return state?.results.status !== 'missing' && hasViewableResults(items);
}

/** Whether what is on screen matches the current project settings. Drives the
 *  "out of date" marking — never whether anything renders at all. */
export function resultsCurrent(state: AnalysisState | null | undefined): boolean {
	return state?.results.status === 'current';
}
