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

/** Whether the Results view has something to show RIGHT NOW. Results exist only
 *  when a CURRENT indicator run produced renderable per-feature results: stale,
 *  missing, or in-progress verdicts mean "results are not there" — the nav entry
 *  locks and the /results route redirects to /indicators. Single definition shared
 *  by the top-bar nav gate, the Dashboard, and the Results page guard so they can
 *  never disagree on "is Results available". */
export function resultsViewable(
	items: readonly IndicatorListItem[],
	state: AnalysisState | null | undefined
): boolean {
	return state?.results.status === 'current' && hasViewableResults(items);
}
