// The project's run history (GET /projects/{id}/workflow-runs), newest first.
import { createQuery, useQueryClient } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import type { components } from '#lib/api/schema.js';

export type HistoryRun = components['schemas']['WorkflowRunHistoryItem'];

/** A new run id in `latestRunId` refetches, so the run joins the list. */
export function runHistoryQuery(
	projectId: () => string | null,
	latestRunId: () => string | null = () => null
) {
	const client = useQueryClient();
	let seen: string | null | undefined; // undefined = effect not run yet
	$effect(() => {
		const id = latestRunId();
		const project = projectId();
		if (seen !== undefined && id !== seen && project)
			void client.invalidateQueries({ queryKey: queryKeys.runHistory(project) });
		seen = id;
	});
	return createQuery<HistoryRun[]>(() => ({
		queryKey: queryKeys.runHistory(projectId() ?? ''),
		enabled: !!projectId(),
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/workflow-runs', {
					params: { path: { project_id: projectId()! }, query: { limit: 20 } }
				})
			).items
	}));
}
