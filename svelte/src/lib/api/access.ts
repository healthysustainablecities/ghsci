// An access view (`GET …/access/{key}/view`): the walking distance to a destination
// read at a threshold, scoring and statistic, per region or per custom area of one
// file. The server decides whether the request is the published method.
import { browser } from '$app/env';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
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
	/** What it is of, whatever its view or distance (`accessScope`). */
	scope: string;
	mode: AccessMode;
	/** The distance of a `within` answer; the published one for `distance`. */
	threshold: number;
	view: AccessView;
	areaGroups: AccessGroup[] | null;
};

type AccessSubject = {
	projectId: string;
	key: string | null;
	version: string | null;
	areas: boolean;
};
/** The destination and the results an answer is of. */
export const accessScope = ({ projectId, key, version, areas }: AccessSubject) =>
	[projectId, key, version, areas].join('|');

/** `key`'s access within `threshold` metres (null: the published one), or the walking
 *  distance to it, for the results `version` names, its squares counted at `breaks`;
 *  with `areas`, of the custom areas of every file too. */
export function accessAnswerQuery(
	input: () => AccessSubject & {
		mode: AccessMode;
		threshold: number | null;
		breaks: readonly number[];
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
					scope: accessScope({ projectId, key, version, areas }),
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
