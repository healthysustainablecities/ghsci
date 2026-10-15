import { browser } from '$app/env';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import { workflowActivity } from '#lib/workflow/activity.svelte.js';
import type { components } from '#lib/api/schema.js';

export type ProjectWorkspaceManifest = components['schemas']['ProjectWorkspaceManifest'];
export type ArtifactStatus = components['schemas']['WorkspaceLayerArtifacts']['status'];
export type WorkspaceIndicatorDescriptor = components['schemas']['WorkspaceIndicatorDescriptor'];
export type WorkspaceReports = components['schemas']['WorkspaceReportArtifacts'];

/** The lightweight project capability boundary. Detailed artifact queries are
 * enabled by this manifest rather than probed independently by every route. */
export function projectWorkspaceQuery(projectId: () => string) {
	return createQuery(() => {
		// Read here, not inside the interval callback, so a run starting re-arms it.
		const running = workflowActivity.running;
		return {
			queryKey: queryKeys.projectWorkspace(projectId()),
			enabled: browser && !!projectId(),
			staleTime: 15_000,
			retry: false,
			// A failed poll keeps polling: the page holds the last answer and says it
			// is reconnecting, which has to stay true until an answer comes.
			refetchInterval: (query) => (running || query.state.status === 'error' ? 1500 : false),
			queryFn: async () =>
				unwrap(
					await api.GET('/api/v1/projects/{project_id}/workspace', {
						params: { path: { project_id: projectId() } }
					})
				)
		};
	});
}
