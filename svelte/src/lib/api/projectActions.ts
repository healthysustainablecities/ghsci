import type { QueryClient } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { queryKeys } from '$lib/api/queryKeys';
import { problemMessage } from '$lib/api/submit';
import { projectStore } from '$lib/stores/project.svelte';

/**
 * Delete a user project and all GHSCI-owned resources, then reconcile client state:
 * close it if active and invalidate the project / layer / indicator caches. Shared by
 * the project selector and Settings → Maintenance so both behave identically.
 * Throws on failure.
 *
 * The server answers 202, not 204 — and the project is nevertheless already gone
 * from every list, because the stage that destroys the authoritative row runs
 * inside the request. What continues in the background is the part that takes
 * minutes: the project database, the artifacts, the control-plane rows. So the
 * caches are invalidated here and there is nothing left for the UI to wait for.
 *
 * The returned operation id is how a deletion that STOPS is found again
 * (`GET /api/v1/project-deletions/{id}`), which is the case a 204 could not
 * express at all.
 */
export async function deleteProjectAndReconcile(
	id: string,
	name: string,
	queryClient: QueryClient
): Promise<string> {
	const { data, error } = await api.DELETE('/api/v1/projects/{project_id}', {
		params: { path: { project_id: id } }
	});
	if (error || !data) throw new Error(problemMessage(error, `Could not delete “${name}”.`));
	if (projectStore.id === id) projectStore.close();
	await Promise.all([
		queryClient.invalidateQueries({ queryKey: queryKeys.projects() }),
		queryClient.invalidateQueries({ queryKey: queryKeys.layers(id) }),
		queryClient.invalidateQueries({ queryKey: queryKeys.projectIndicators(id) })
	]);
	return data.operation_id;
}
