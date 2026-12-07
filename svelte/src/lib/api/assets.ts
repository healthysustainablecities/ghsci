// TanStack Query factory for the Data page: the project's file-asset
// inventory (raw source files recorded at ingest time, joined with their
// source citations) and the satellite scenes it read, of which no file is
// kept. Metadata only — the page never renders raw bytes.
import { browser } from '$app/env';
import { createQuery } from '@tanstack/svelte-query';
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
