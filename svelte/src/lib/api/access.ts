// An access view (`GET …/access/{key}/view`): the walking distance to a destination
// read at a threshold, scoring and statistic, per region or per custom area of one
// file. The server decides whether the request is the published method.
import { browser } from '$app/env';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { statusOf, unwrap } from '#lib/api/submit.js';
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
 *  no key or no version, nothing to ask. `data` is null when these results have no such view.
 *  A run holding the database is an error instead (409), never that answer: the
 *  caller invalidates the query when the run lets go. */
export function accessViewQuery(
	projectId: () => string,
	key: () => string | null,
	version: () => string | null
) {
	return createQuery(() => {
		// Read here, not in the fetch: that can run after the asking component is gone.
		const [id, destination, results] = [projectId(), key(), version()];
		return {
			queryKey: queryKeys.accessView(id, destination ?? '', results ?? ''),
			enabled: browser && !!id && !!destination && !!results,
			// The server keeps the newest rasters only: each time a map is first shown it is
			// asked again, which writes a dropped one.
			staleTime: 0,
			queryFn: async ({ signal }) => {
				const result = await getAccessView(id, destination!, {}, signal);
				if ((result.error as { code?: string } | undefined)?.code === 'precondition_failed')
					return null;
				return unwrap(result);
			}
		};
	});
}

/** The walking map of `view`: its rasters' addresses, null for none, how far its search
 *  went, and where it stands: still to be read, kept from readers by a run
 *  (`unsettled`: there may be one), or known. */
export function walkingMap(
	projectId: string,
	view: ReturnType<typeof accessViewQuery>,
	/** Why the view is unread (`lastFailure`), or null. */
	failure: unknown,
	unsettled: boolean
) {
	const { data } = view;
	const url = (key: string | null | undefined) =>
		key ? `/api/v1/projects/${projectId}/rasters/${key}.json` : null;
	return {
		url: url(data?.distance_raster_key),
		none: url(data?.no_result_raster_key),
		horizon: data?.horizon_m ?? null,
		state:
			data === undefined && failure !== null
				? unsettled && statusOf(failure) === 409
					? 'busy'
					: 'ready'
				: // Keys read before this map was shown wait for the server to say they stand.
					view.isPending || (view.isFetching && !view.isFetchedAfterMount)
					? 'pending'
					: 'ready'
	} as const;
}
