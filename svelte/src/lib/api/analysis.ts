import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { queryKeys } from '$lib/api/queryKeys';
import { unwrap } from '$lib/api/submit';
import { hasViewableResults, type IndicatorListItem } from '$lib/api/indicators';
import { workflowActivity } from '$lib/workflow/activity.svelte';
import type { components } from '$lib/api/schema';

// Generated from the backend Pydantic models (openapi-typescript) instead of
// hand-typed mirrors, so the frontend types can't drift from the API contract.
export type AnalysisState = components['schemas']['AnalysisState'];
export type AnalysisComponentState = components['schemas']['AnalysisComponentState'];
export type AnalysisStatus = AnalysisState['overall_status'];

export function analysisStateQuery(projectId: () => string) {
	return createQuery(() => ({
		queryKey: queryKeys.analysisState(projectId()),
		enabled: browser && !!projectId(),
		staleTime: 15_000,
		refetchInterval: workflowActivity.running ? 1500 : false,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/analysis/state', {
					params: { path: { project_id: projectId() } }
				})
			)
	}));
}

/** Whether a published phase output EXISTS and may be reasoned about.
 *
 * `running` counts as available so an unrelated phase (report generation, say)
 * can keep reading the last published generation while it works. `stale`,
 * `incomplete` and `failed` never leak stored artifacts into consumers.
 *
 * ⚠ This is NOT the test for "safe to paint". It used to be, on the argument
 * that phase publication is atomic — but the indicator catalog does not read the
 * published phase output, it reads committed result sets PER SLUG. Mid-run that
 * listing is a mixture of the last generation and the one replacing it, so a
 * selected metric's numbers can change under the user. Anything that renders an
 * output must use {@link outputIsSettled} instead. */
function outputIsAvailable(component: AnalysisComponentState | null | undefined): boolean {
	return component?.status === 'current' || component?.status === 'running';
}

/** Whether a published output is settled: present AND not being replaced right
 *  now. The rendering boundary — see the warning on {@link outputIsAvailable}. */
export function outputIsSettled(component: AnalysisComponentState | null | undefined): boolean {
	return component?.status === 'current';
}

/** Whether indicator results exist for the current project (they may be mid-replacement). */
export function resultsAvailable(
	items: readonly IndicatorListItem[],
	state: AnalysisState | null | undefined
): boolean {
	return (
		outputIsAvailable(state?.indicators) &&
		outputIsAvailable(state?.results) &&
		hasViewableResults(items)
	);
}

/** Whether indicator results are safe to PAINT: one settled generation, whole. */
export function resultsSettled(
	items: readonly IndicatorListItem[],
	state: AnalysisState | null | undefined
): boolean {
	return (
		outputIsSettled(state?.indicators) &&
		outputIsSettled(state?.results) &&
		hasViewableResults(items)
	);
}
