// TanStack Query factory for the Data page: the project's file-asset
// inventory (raw source files recorded at ingest time, joined with their
// source citations). Metadata only — the page never renders raw bytes.
import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { queryKeys } from '$lib/api/queryKeys';
import { unwrap } from '$lib/api/submit';
import type { components } from '$lib/api/schema';

export type AssetItem = components['schemas']['AssetItem'];
export type AssetList = components['schemas']['AssetListResponse'];

/** The raw-zone inventory. 409s (`pipeline_running`) while a run holds the
 *  project DB; invalidate `['project-assets', id]` after a build. */
export function projectAssetsQuery(projectId: () => string) {
	return createQuery(() => ({
		queryKey: queryKeys.projectAssets(projectId()),
		enabled: browser && !!projectId(),
		staleTime: 30_000,
		retry: false,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/assets', {
					params: { path: { project_id: projectId() }, query: { zone: 'raw' } }
				})
			) as AssetList
	}));
}

/** Launch the project's data-preparation pipeline. `refresh=true` forces a re-download /
 *  re-compute of cached external sources before rebuilding derived map data. */
export async function triggerDataPreparation(
	projectId: string,
	config: unknown,
	options: { refresh?: boolean } = {}
) {
	return api.POST('/api/v1/projects/{project_id}/data-preparation/run', {
		params: { path: { project_id: projectId }, query: { refresh: options.refresh ?? false } },
		body: config as never
	});
}

/** Launch a source refresh (`POST /data-preparation/run?refresh=true`): re-download
 *  / re-compute every cached source for this project, pulling the latest upstream
 *  snapshot (e.g. the current OSM/Overpass extract). Returns the raw response so
 *  callers can branch on errors / read the run_id. */
export async function triggerRefreshSources(projectId: string, config: unknown) {
	return triggerDataPreparation(projectId, config, { refresh: true });
}
