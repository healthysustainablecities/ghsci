// TanStack Query factory for the Data page: the project's file-asset
// inventory (raw source files recorded at ingest time, joined with their
// source citations). Metadata only — the page never renders raw bytes.
import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { unwrap } from '$lib/api/submit';
import type { components } from '$lib/api/schema';

export type AssetItem = components['schemas']['AssetItem'];
export type AssetList = components['schemas']['AssetListResponse'];

/** The raw-zone inventory. 409s (`pipeline_running`) while a run holds the
 *  project DB; invalidate `['project-assets', id]` after a build. */
export function projectAssetsQuery(projectId: () => string) {
	return createQuery(() => ({
		queryKey: ['project-assets', projectId()],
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

/** Launch a 'refresh sources' rebuild (`POST /apply?refresh=true`): re-download
 *  / re-compute every cached source for this project, pulling the latest upstream
 *  snapshot (e.g. the current OSM/Overpass extract). Returns the raw response so
 *  callers can branch on errors / read the run_id. */
export async function triggerRefreshSources(projectId: string, config: unknown) {
	return api.POST('/api/v1/projects/{project_id}/apply', {
		params: { path: { project_id: projectId }, query: { refresh: true } },
		body: config as never
	});
}

/** "12.3 MB"-style humanized byte size. */
export function formatBytes(size: number | null | undefined): string {
	if (size == null) return '—';
	if (size < 1024) return `${size} B`;
	const units = ['KB', 'MB', 'GB', 'TB'];
	let value = size;
	let unit = 'B';
	for (const next of units) {
		if (value < 1024) break;
		value /= 1024;
		unit = next;
	}
	return `${value.toFixed(value >= 100 ? 0 : 1)} ${unit}`;
}
