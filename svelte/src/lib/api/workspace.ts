import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { queryKeys } from '$lib/api/queryKeys';
import { unwrap } from '$lib/api/submit';
import type { components } from '$lib/api/schema';

export type ProjectWorkspaceManifest = components['schemas']['ProjectWorkspaceManifest'];
export type ArtifactStatus = components['schemas']['WorkspaceLayerArtifacts']['status'];
export type WorkspaceAction = ProjectWorkspaceManifest['actions'][number];

/** The lightweight project capability boundary. Detailed artifact queries are
 * enabled by this manifest rather than probed independently by every route. */
export function projectWorkspaceQuery(projectId: () => string) {
	return createQuery(() => ({
		queryKey: queryKeys.projectWorkspace(projectId()),
		enabled: browser && !!projectId(),
		staleTime: 15_000,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/workspace', {
					params: { path: { project_id: projectId() } }
				})
			)
	}));
}
