import { browser } from '$app/env';
import { createQuery, queryOptions } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { pollInterval } from '#lib/api/queryClient.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import { workflowActivity } from '#lib/workflow/activity.svelte.js';
import type { components } from '#lib/api/schema.js';

export type ProjectWorkspaceManifest = components['schemas']['ProjectWorkspaceManifest'];
export type WorkspaceIndicatorDescriptor = components['schemas']['WorkspaceIndicatorDescriptor'];
export type WorkspaceReports = components['schemas']['WorkspaceReportArtifacts'];

/** Names the results published as `items`: another run's are another version. Null with
 *  none. */
export const resultVersion = (
	items: readonly { result_set_id?: string | null }[] | undefined
): string | null => (items ?? []).map((item) => item.result_set_id).join(',') || null;

/** How often the workspace and the analysis state are read again: every 5 s during a
 * run, as both are heavy for the server. The run's progress has its own light poll, at
 * 1.5 s, and the top bar has both read at once when a phase or the run ends. */
export function heavyReadInterval(running: boolean) {
	return pollInterval(() => (running ? 5000 : false));
}

export function projectWorkspaceOptions(projectId: string) {
	return queryOptions({
		queryKey: queryKeys.projectWorkspace(projectId),
		staleTime: 15_000,
		retry: false,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/workspace', {
					params: { path: { project_id: projectId } }
				})
			)
	});
}

/** The lightweight project capability boundary. Detailed artifact queries are
 * enabled by this manifest rather than probed independently by every route. */
export function projectWorkspaceQuery(projectId: () => string) {
	return createQuery(() => {
		// Read here, not inside the interval callback, so a run starting re-arms it.
		const running = workflowActivity.running;
		return {
			...projectWorkspaceOptions(projectId()),
			enabled: browser && !!projectId(),
			refetchInterval: heavyReadInterval(running)
		};
	});
}
