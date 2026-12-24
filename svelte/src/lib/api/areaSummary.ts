// Every custom area with its published figures (`GET …/area-summary`): one GeoJSON
// FeatureCollection, the figures in each feature's properties under their slugs.
import { browser } from '$app/env';
import { createQuery, queryOptions } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import type { components } from '#lib/api/schema.js';

export type AreaSummary = components['schemas']['AreaSummaryResponse'];

/** `version` identifies the published area results (their result-set ids); null =
 *  none published, nothing to fetch. One version's figures never change. */
export function areaSummaryOptions(projectId: string, version: string | null) {
	return queryOptions({
		queryKey: queryKeys.areaSummary(projectId, version ?? ''),
		staleTime: Infinity,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/area-summary', {
					params: { path: { project_id: projectId } }
				})
			)
	});
}

export function areaSummaryQuery(projectId: () => string, version: () => string | null) {
	return createQuery(() => ({
		...areaSummaryOptions(projectId(), version()),
		enabled: browser && !!projectId() && !!version()
	}));
}
