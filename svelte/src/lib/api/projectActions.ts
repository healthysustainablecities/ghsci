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
 * express at all — and, via `awaitProjectDeletion`, how a caller waits out the
 * background stages when it has a reason to.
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

/**
 * Wait for a project deletion's BACKGROUND stages to finish.
 *
 * Most callers do not need this: the authoritative row is destroyed inside the
 * DELETE request, so the project is already gone from every list. The stage that
 * matters here is the LAST one — removing the control-plane mirror row — because
 * until it lands, that owner still holds `(owner_id, codename)` there, and
 * instantiating the same template again commits in DuckDB and then fails the
 * mirror's unique index. The picker waits so it can keep the template's card
 * disabled instead of offering a click whose only outcome is a 409.
 *
 * Resolves when the operation stops moving — `done`, or stuck. It never rejects:
 * a deletion whose status cannot be read must not strand the card as busy
 * forever, so anything unexpected resolves and the server-side check remains the
 * real guard. `attempts` bounds the wait for exactly that reason.
 */
export async function awaitProjectDeletion(
	operationId: string,
	{ attempts = 40, intervalMs = 500 }: { attempts?: number; intervalMs?: number } = {}
): Promise<void> {
	for (let i = 0; i < attempts; i++) {
		const { data, error } = await api.GET('/api/v1/project-deletions/{operation_id}', {
			params: { path: { operation_id: operationId } }
		});
		// A 404 means the ledger no longer knows it — nothing left to wait for.
		if (error || !data || data.status === 'done') return;
		await new Promise((resolve) => setTimeout(resolve, intervalMs));
	}
}
