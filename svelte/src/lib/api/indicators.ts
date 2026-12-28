// TanStack Query factory for a project's indicator catalog and computed status.
import { createQuery, queryOptions } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { forProject, unwrap } from '#lib/api/submit.js';
import { resultVersion } from '#lib/api/workspace.js';
import type { components } from '#lib/api/schema.js';

export type IndicatorListItem = components['schemas']['IndicatorListItem'];
type IndicatorList = components['schemas']['IndicatorListResponse'];

/** The project's indicator catalog joined with computed status — the single
 *  authoritative "which indicators are computed" read-model, shared by the
 *  project Overview, Settings › Indicators and Settings › Maintenance (same query
 *  key → one cache entry).
 *
 *  `staleTime: Infinity` so a fetch while a run holds the DB (computed reads
 *  false) can't clobber the last-known state.
 *
 *  It does NOT poll during a compute, deliberately: this listing is a per-slug
 *  frontier, not the published phase output, so a selected metric's values would
 *  change under the user mid-run. The top bar (`AppTopBar`) invalidates this key as
 *  each phase ends. */
export function projectIndicatorsQuery(projectId: () => string) {
	return createQuery(() => ({
		...projectIndicatorsOptions(projectId()),
		enabled: !!projectId()
	}));
}

export function projectIndicatorsOptions(projectId: string) {
	return queryOptions({
		queryKey: queryKeys.projectIndicators(projectId),
		staleTime: Infinity,
		retry: false,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/indicators', forProject(projectId))
			) as IndicatorList
	});
}

/** Names the whole-city results the listing has published; null with none. */
export const cityResultVersion = (listing: IndicatorList | undefined): string | null =>
	resultVersion(
		(listing?.items ?? []).filter((item) => item.computed && item.result_grain === 'region')
	);
