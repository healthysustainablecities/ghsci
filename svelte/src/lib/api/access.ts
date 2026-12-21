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

const getAccessView = (
	projectId: string,
	key: string,
	query: AccessViewQuery,
	signal: AbortSignal
) =>
	api.GET('/api/v1/projects/{project_id}/access/{key}/view', {
		params: { path: { project_id: projectId, key }, query },
		signal
	});

/** `null` on any 409: the view is not computed, or a run holds the project's
 *  database. Either way the reader keeps what is on screen. */
export async function fetchAccessView(
	...request: Parameters<typeof getAccessView>
): Promise<AccessView | null> {
	const result = await getAccessView(...request);
	if (result.response.status === 409) return null;
	return unwrap(result);
}

/** The published view of `key` for the results `version` names (as `citySummaryQuery`);
 *  no version, nothing to ask. `data` is null when these results have no such view.
 *  A run holding the database is an error instead (409), never that answer: the
 *  caller invalidates the query when the run lets go. */
export function accessViewQuery(
	projectId: () => string,
	key: string,
	version: () => string | null
) {
	return createQuery(() => ({
		queryKey: queryKeys.accessView(projectId(), key, version() ?? ''),
		enabled: browser && !!projectId() && !!version(),
		staleTime: Infinity,
		queryFn: async ({ signal }) => {
			const result = await getAccessView(projectId(), key, {}, signal);
			if ((result.error as { code?: string } | undefined)?.code === 'precondition_failed')
				return null;
			return unwrap(result);
		}
	}));
}
