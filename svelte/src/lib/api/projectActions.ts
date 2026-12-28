import type { QueryClient } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import * as m from '#lib/paraglide/messages.js';
import { projectStore } from '#lib/stores/project.svelte.js';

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
	const data = unwrap(
		await api.DELETE('/api/v1/projects/{project_id}', {
			params: { path: { project_id: id } }
		}),
		`Could not delete “${name}”.`
	);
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

/** Rename a project from the outside: the project list, not its own settings.
 *  The name lives in the draft, so the draft is read and written back whole. The
 *  project open in this tab is renamed through the store instead, whose autosave
 *  owns that draft and would otherwise write the old name back. */
export async function renameProject(
	id: string,
	name: string,
	queryClient: QueryClient
): Promise<void> {
	if (projectStore.id === id) {
		const before = projectStore.config.name;
		projectStore.config.name = name;
		if (!(await projectStore.saved())) {
			const reason = projectStore.failure?.reason;
			if (projectStore.id === id) projectStore.config.name = before; // or a later save would rename it
			throw new Error(reason ?? m.project_rename_failed());
		}
	} else {
		// The stored draft always carries its codename; the generated type cannot say so.
		const read = await api.GET('/api/v1/projects/{project_id}/draft', {
			params: { path: { project_id: id } }
		});
		const draft = unwrap(read) as Record<string, unknown> & { codename: string };
		unwrap(
			await api.PUT('/api/v1/projects/{project_id}/draft', {
				params: {
					path: { project_id: id },
					header: { 'if-match': read.response.headers.get('etag') }
				},
				body: { ...draft, name }
			})
		);
	}
	await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
}

/** A new project with `id`'s settings under `name`; resolves to the copy's id.
 *  The id is chosen here, so a retry after a failure lands on the same copy. */
export async function duplicateProject(
	id: string,
	name: string,
	queryClient: QueryClient,
	copyId: string = crypto.randomUUID()
): Promise<string> {
	unwrap(
		await api.POST('/api/v1/projects/{project_id}/duplicate', {
			params: { path: { project_id: id } },
			body: { project_id: copyId, name }
		})
	);
	await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
	return copyId;
}
