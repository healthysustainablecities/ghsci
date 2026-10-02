// TanStack Query factories for the Indicators page: the catalog + computed
// status listing, and the explicit "Compute indicators" trigger. Indicator
// computation is a separate pipeline from data ingestion — the Explore map
// auto-builds layers (ingest-only apply); indicators run only on demand here.
import { browser } from '$app/env';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import type { components } from '#lib/api/schema.js';

export type IndicatorListItem = components['schemas']['IndicatorListItem'];
export type IndicatorList = components['schemas']['IndicatorListResponse'];

/** The project's indicator catalog joined with computed status — the single
 *  authoritative "which indicators are computed" read-model, shared by the
 *  Analysis rail's catalog panel and the onboarding signals (same query key → one
 *  cache entry).
 *
 *  `staleTime: Infinity` so a fetch while a run holds the DB (computed reads
 *  false) can't clobber the last-known state.
 *
 *  It does NOT poll during a compute, deliberately. It used to, at 1.5 s, to track
 *  committed result sets live — but this listing is a per-slug frontier, not the
 *  published phase output, so watching it meant rows flipping one at a time, the
 *  computed ratio ticking, and a selected metric's values changing under the user
 *  mid-run. Nothing consumes a half-replaced generation any more (see
 *  `resultsSettled`), so there is nothing to poll FOR: the Analysis page
 *  invalidates this key when the workflow reaches a terminal state. */
export function projectIndicatorsQuery(projectId: () => string) {
	return createQuery(() => ({
		queryKey: queryKeys.projectIndicators(projectId()),
		enabled: browser && !!projectId(),
		staleTime: Infinity,
		retry: false,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/indicators', {
					params: { path: { project_id: projectId() } }
				})
			) as IndicatorList
	}));
}
