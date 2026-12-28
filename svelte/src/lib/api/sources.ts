// What the Data page reads: the sources behind the project's results, and the
// snapshots saved of its city.
import { browser } from '$app/env';
import { createQuery, queryOptions } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import type { components } from '#lib/api/schema.js';

export type DataSource = components['schemas']['DataSource'];

/** The sources of the data the project publishes now: a run in progress changes nothing. */
export function projectSourcesOptions(projectId: string) {
	return queryOptions({
		queryKey: queryKeys.projectSources(projectId),
		staleTime: 30_000,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/sources', {
					params: { path: { project_id: projectId } }
				})
			)
	});
}

export function projectSourcesQuery(projectId: () => string) {
	return createQuery(() => ({
		...projectSourcesOptions(projectId()),
		enabled: browser && !!projectId()
	}));
}

/** The snapshots saved of the project's city. */
export function citySnapshotsOptions(projectId: string) {
	return queryOptions({
		queryKey: queryKeys.citySnapshots(projectId),
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/city-snapshots', {
					params: { path: { project_id: projectId } }
				})
			)
	});
}
