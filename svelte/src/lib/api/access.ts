// An access view (`GET …/access/{key}/view`): the walking distance to a destination
// read at a threshold, scoring and statistic, per region or per custom area of one
// file. The server decides whether the request is the published method.
import { browser } from '$app/env';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import type { components, operations } from '#lib/api/schema.js';

export type AccessView = components['schemas']['AccessViewResponse'];
export type AccessViewQuery = NonNullable<operations['get_access_view']['parameters']['query']>;

/** `null` when the project has not computed this view's figures since it changed
 *  (409): the reader should run the analysis, not read an error. */
export async function fetchAccessView(
	projectId: string,
	key: string,
	query: AccessViewQuery,
	signal: AbortSignal
): Promise<AccessView | null> {
	const result = await api.GET('/api/v1/projects/{project_id}/access/{key}/view', {
		params: { path: { project_id: projectId, key }, query },
		signal
	});
	if (result.response.status === 409) return null;
	return unwrap(result);
}

/** The published view of `key` for the results `version` names (as `citySummaryQuery`);
 *  no version, nothing to ask. `data` is null when the project has no such view. */
export function accessViewQuery(
	projectId: () => string,
	key: string,
	version: () => string | null
) {
	return createQuery(() => ({
		queryKey: queryKeys.accessView(projectId(), key, version() ?? ''),
		enabled: browser && !!projectId() && !!version(),
		queryFn: ({ signal }) => fetchAccessView(projectId(), key, {}, signal)
	}));
}
