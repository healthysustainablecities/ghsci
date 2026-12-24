import { browser } from '$app/env';
import { createQuery, queryOptions } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import { heavyReadInterval } from '#lib/api/workspace.js';
import { workflowActivity } from '#lib/workflow/activity.svelte.js';
import type { components } from '#lib/api/schema.js';

// Generated from the backend Pydantic models (openapi-typescript) instead of
// hand-typed mirrors, so the frontend types can't drift from the API contract.
export type AnalysisState = components['schemas']['AnalysisState'];

export function analysisStateOptions(projectId: string) {
	return queryOptions({
		queryKey: queryKeys.analysisState(projectId),
		staleTime: 15_000,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/analysis/state', {
					params: { path: { project_id: projectId } }
				})
			)
	});
}

export function analysisStateQuery(projectId: () => string) {
	return createQuery(() => ({
		...analysisStateOptions(projectId()),
		enabled: browser && !!projectId(),
		refetchInterval: heavyReadInterval(workflowActivity.running)
	}));
}
