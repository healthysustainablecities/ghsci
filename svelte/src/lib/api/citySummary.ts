// The city's whole-city figures (`GET …/city-summary`): every published
// region-grain result with the 25-city reference the spatial report uses.
import { browser } from '$app/env';
import { createQuery, queryOptions } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import type { components } from '#lib/api/schema.js';

export type CitySummary = components['schemas']['CitySummaryResponse'];
export type CityFigure = components['schemas']['CityFigure'];

/** `version` identifies the published region results (their result-set ids, from
 *  the project's indicator listing); null = none published, nothing to fetch.
 *  One version's figures never change, so they never go stale. */
export function citySummaryOptions(projectId: string, version: string | null) {
	return queryOptions({
		queryKey: queryKeys.citySummary(projectId, version ?? ''),
		staleTime: Infinity,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/city-summary', {
					params: { path: { project_id: projectId } }
				})
			)
	});
}

export function citySummaryQuery(projectId: () => string, version: () => string | null) {
	return createQuery(() => ({
		...citySummaryOptions(projectId(), version()),
		enabled: browser && !!projectId() && !!version()
	}));
}

/** Several projects' city summaries, in `projectIds` order, for the comparison.
 *  A project this user cannot read, or one mid-run, is null: its column shows
 *  no figures rather than failing the rest. */
export function cityCompareQuery(projectIds: () => string[]) {
	return createQuery(() => ({
		queryKey: queryKeys.cityCompare(projectIds()),
		enabled: browser && projectIds().length > 0,
		queryFn: () =>
			Promise.all(
				projectIds().map(
					async (projectId) =>
						((
							await api.GET('/api/v1/projects/{project_id}/city-summary', {
								params: { path: { project_id: projectId } }
							})
						).data ?? null) as CitySummary | null
				)
			)
	}));
}
