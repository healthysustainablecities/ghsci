import type { QueryClient } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { queryKeys } from '$lib/api/queryKeys';
import { problemMessage } from '$lib/api/submit';
import { projectStore } from '$lib/stores/project.svelte';

/**
 * Delete a user project and all GHSCI-owned resources, then reconcile client state:
 * close it if active and invalidate the project / layer / indicator caches. Shared by
 * the project selector and Settings → Maintenance so both behave identically
 * (built-in examples are protected server-side with a 403). Throws on failure.
 */
export async function deleteProjectAndReconcile(
	id: string,
	name: string,
	queryClient: QueryClient
): Promise<void> {
	const { error } = await api.DELETE('/api/v1/projects/{project_id}', {
		params: { path: { project_id: id } }
	});
	if (error) throw new Error(problemMessage(error, `Could not delete “${name}”.`));
	if (projectStore.id === id) projectStore.close();
	await Promise.all([
		queryClient.invalidateQueries({ queryKey: queryKeys.projects() }),
		queryClient.invalidateQueries({ queryKey: queryKeys.layers(id) }),
		queryClient.invalidateQueries({ queryKey: queryKeys.projectIndicators(id) })
	]);
}
