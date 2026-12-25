// TanStack Query factory for the Data page: the project's file-asset
// inventory (raw source files recorded at ingest time, joined with their
// source citations) and the satellite scenes it read, of which no file is
// kept. Metadata only — the page never renders raw bytes.
import { browser } from '$app/env';
import { createQuery, queryOptions } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import type { components } from '#lib/api/schema.js';

export type AssetItem = components['schemas']['AssetItem'];
export type AssetRead = components['schemas']['AssetRead'];
type AssetList = components['schemas']['AssetListResponse'];

/** The raw-zone inventory and the scenes read. 409s (`pipeline_running`) while a run holds the
 *  project DB; invalidate `['project-assets', id]` after a build. */
export function projectAssetsQuery(projectId: () => string) {
	return createQuery(() => ({
		...projectAssetsOptions(projectId()),
		enabled: browser && !!projectId()
	}));
}

export function projectAssetsOptions(projectId: string) {
	return queryOptions({
		queryKey: queryKeys.projectAssets(projectId),
		staleTime: 30_000,
		retry: false,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/assets', {
					params: { path: { project_id: projectId }, query: { zone: 'raw' } }
				})
			) as AssetList
	});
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
