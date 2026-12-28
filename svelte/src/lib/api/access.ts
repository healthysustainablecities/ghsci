// An access view (`GET …/access/{key}/view`): the walking distance to a destination
// read at a threshold, scoring and statistic, per region or per custom area of one
// file. The server decides whether the request is the published method.
import { browser } from '$app/env';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { statusOf, unwrap } from '#lib/api/submit.js';
import { foldClasses, walkingScale } from '#lib/choropleth/index.js';
import { WALKING_LIMITS_M } from '#lib/colours/index.js';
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

/** The view asked for; null when the published results have no such view. A run holding
 *  the project's database is an error instead (409): asked again until it lets go. */
async function fetchAccessView(
	...request: Parameters<typeof getAccessView>
): Promise<AccessView | null> {
	const result = await getAccessView(...request);
	if ((result.error as { code?: string } | undefined)?.code === 'precondition_failed') return null;
	return unwrap(result);
}

/** The address of the value raster `key` of a project; null for none. */
export const rasterUrl = (projectId: string, key: string | null | undefined) =>
	key ? `/api/v1/projects/${projectId}/rasters/${key}.json` : null;

type AccessGroup = AccessView['groups'][number];

/** How a reader sees the access to a destination: the residents within a distance of it,
 *  or how far the walk to it is. */
export type AccessMode = 'within' | 'distance';

/** One view: the city's, and every area file's groups. */
export type AccessAnswer = {
	mode: AccessMode;
	/** The distance of a `within` answer; the published one for `distance`. */
	threshold: number;
	view: AccessView;
	areaGroups: AccessGroup[] | null;
};

/** `key`'s access within `threshold` metres (null: the published one), or the walking
 *  distance to it, for the results `version` names, its squares counted at `breaks`;
 *  with `areas`, of the custom areas of every file too. */
export function accessAnswerQuery(
	input: () => {
		projectId: string;
		key: string | null;
		version: string | null;
		mode: AccessMode;
		threshold: number | null;
		breaks: readonly number[];
		areas: boolean;
	}
) {
	return createQuery<AccessAnswer | null>(() => {
		const { projectId, key, version, mode, threshold, breaks, areas } = input();
		const queryKey = queryKeys.accessAnswer(
			projectId,
			key ?? '',
			version ?? '',
			areas,
			mode,
			threshold,
			breaks
		);
		return {
			queryKey,
			enabled: browser && !!projectId && !!key && !!version,
			// Each reading is another object: the controller tells a new one by it.
			structuralSharing: false,
			queryFn: async ({ signal }): Promise<AccessAnswer | null> => {
				const asked: AccessViewQuery =
					mode === 'distance'
						? { statistic: 'median_distance' }
						: threshold === null
							? {}
							: { threshold_m: threshold };
				const view = await fetchAccessView(
					projectId,
					key!,
					{ ...asked, breaks: [...breaks] },
					signal
				);
				if (!view) return null;
				const files = areas ? view.area_files : [];
				const areaViews = await Promise.all(
					files.map(({ source_id }) =>
						fetchAccessView(projectId, key!, { ...asked, unit: `area:${source_id}` }, signal)
					)
				);
				return {
					mode,
					threshold: threshold ?? view.published.threshold_m,
					view,
					areaGroups: files.length ? areaViews.flatMap((found) => found?.groups ?? []) : null
				};
			}
		};
	});
}

/** The walk to `key`, its squares counted at every limit a walk can have, for the
 *  results `version` names (as `citySummaryQuery`);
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
			queryFn: ({ signal }) =>
				fetchAccessView(
					id,
					destination!,
					// How far the walk was searched, which leaves some out, comes with the answer.
					{ statistic: 'median_distance', breaks: [...WALKING_LIMITS_M] },
					signal
				)
		};
	});
}

/** The walking map of `view`: its rasters' addresses, null for none, what is walked to and
 *  how far it was searched, the squares and residents per class, and where it stands:
 *  still to be read, kept from readers by a run
 *  (`unsettled`: there may be one), or known. */
export function walkingMap(
	projectId: string,
	view: ReturnType<typeof accessViewQuery>,
	/** Why the view is unread (`lastFailure`), or null. */
	failure: unknown,
	unsettled: boolean
) {
	const { data } = view;
	return {
		url: rasterUrl(projectId, data?.distance_raster_key),
		none: rasterUrl(projectId, data?.no_result_raster_key),
		walk: data ?? null,
		tally: data?.classes ? foldClasses(data.classes, walkingScale(data.horizon_m).breaks) : null,
		resultSetId: null,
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
