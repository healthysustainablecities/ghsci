// The walking distance a reader explores the access metric on the map at: kept per
// project and destination in localStorage (never in the config), starting at the
// published threshold. Every figure is the access view's and carries the distance it
// was read at, so an old share is never shown for a new distance.
import { accessAnswerQuery, type AccessAnswer } from '#lib/api/access.js';
import { lastFailure } from '#lib/api/lastFailure.svelte.js';
import { useRasterTileJson } from '#lib/api/layers.js';
import { isHeldByRun } from '#lib/api/queryClient.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import * as msg from '#lib/paraglide/messages.js';
import { ACCESS_THRESHOLD_PREFIX } from '#lib/stores/resetAll.js';
import { formatNumber } from '#lib/utils.js';
import { useQueryClient } from '@tanstack/svelte-query';

export const ACCESS_STEP_M = 50;
export const MIN_THRESHOLD_M = 100;

export interface AccessController {
	/** The distance the control holds; null until the published one is read. */
	readonly value: number | null;
	/** The latest answer, with the distance it was read at; it lags `value` while a
	 *  read is on its way. */
	readonly answer: AccessAnswer | null;
	/** `answer` when it is for `value`, else null (still reading). */
	readonly current: AccessAnswer | null;
	/** The last read failed; `value` went back to the answered distance, if any. */
	readonly failed: boolean;
	set(metres: number): void;
	/** The legend's title at the answered distance. */
	readonly legendTitle: string | null;
	/** The squares at the answered distance: a raster's TileJSON, null when the view has
	 *  none, undefined while the published raster stands. */
	readonly rasterUrl: string | null | undefined;
}

/** `key`: the destination of the access metric on the map, or null. `version`: the
 *  published results; new ones are read anew. `areas`: the user's areas are on the map,
 *  so their figures are read too. Call during component init. */
export function createAccessController(
	input: () => { projectId: string; key: string | null; version: string | null; areas: boolean }
): AccessController {
	const queryClient = useQueryClient();
	const slot = $derived.by(() => {
		const { projectId, key } = input();
		return key && `${ACCESS_THRESHOLD_PREFIX}${projectId}:${key}`;
	});

	// Read first: it says where the control starts and how far it goes.
	const publishedQuery = accessAnswerQuery(() => ({ ...input(), threshold: null }));
	const limits = $derived(publishedQuery.data?.view ?? null);

	/** The distance chosen in this visit, per slot: later than the stored one. */
	let chosen = $state<{ slot: string; metres: number } | null>(null);
	const value = $derived.by(() => {
		if (!slot || !limits) return null;
		const published = limits.published.threshold_m;
		const metres =
			chosen?.slot === slot ? chosen.metres : Number(localStorage.getItem(slot)) || published;
		// The published threshold exactly; any other is on the control's grid.
		if (metres === published) return published;
		const reachable = Math.min(metres, limits.horizon_m);
		return Math.max(MIN_THRESHOLD_M, Math.floor(reachable / ACCESS_STEP_M) * ACCESS_STEP_M);
	});
	const query = accessAnswerQuery(() => ({
		...input(),
		threshold: value === limits?.published.threshold_m ? null : value
	}));
	/** What an answer is of, whatever its distance: another destination's, or another
	 *  run's, is never shown for it. */
	const scope = $derived(slot && [slot, input().version, input().areas].join('|'));
	// Kept while another distance is read, or held back by a run (409).
	let last = $state.raw<{ scope: string; answer: AccessAnswer } | null>(null);
	$effect(() => {
		if (scope && query.data) last = { scope, answer: query.data };
	});
	const answer = $derived(
		query.data ?? (last?.scope === scope ? last.answer : null) ?? publishedQuery.data ?? null
	);
	const current = $derived(answer && answer.threshold === value ? answer : null);

	/** The distance that could not be read; the control then goes back to the answered
	 *  one. The stored one stays, to be asked for at the next visit. */
	let refused = $state<{ scope: string; metres: number } | null>(null);
	$effect(() => {
		if (!slot || !scope || !query.isError || query.data || !answer || value === null) return;
		if (isHeldByRun(query.error)) return;
		refused = { scope, metres: value };
		chosen = { slot, metres: answer.threshold };
	});
	const publishedFailure = lastFailure(publishedQuery);
	const failed = $derived(
		(refused !== null && refused.scope === scope && refused.metres !== value) ||
			(!limits && publishedFailure.current !== null && !isHeldByRun(publishedFailure.current))
	);

	const rasterUrl = $derived.by(() => {
		const { projectId, areas } = input();
		// At the published distance the view's squares are the published ones.
		if (!answer || areas || !answer.view.exploratory) return undefined;
		const key = answer.view.raster_key;
		return key ? `/api/v1/projects/${projectId}/rasters/${key}.json` : null;
	});
	// The server prunes old view rasters: one gone is written again by reading its view
	// again, once per address.
	const tileJson = useRasterTileJson(() => rasterUrl ?? null);
	const retried: string[] = []; // not reactive: read only by the effect below
	$effect(() => {
		const url = rasterUrl;
		if (!url || !tileJson.failed || retried.includes(url)) return;
		retried.push(url);
		void query
			.refetch()
			.then(() => queryClient.resetQueries({ queryKey: queryKeys.rasterTileJson(url) }));
	});

	return {
		get value() {
			return value;
		},
		get answer() {
			return answer;
		},
		get current() {
			return current;
		},
		get failed() {
			return failed;
		},
		set(metres) {
			if (!slot) return;
			refused = null;
			chosen = { slot, metres };
			localStorage.setItem(slot, String(metres));
		},
		get legendTitle() {
			return (
				answer &&
				msg.access_threshold_legend({
					distance: `${formatNumber(answer.threshold)} m`,
					destination: answer.view.destination_indefinite
				})
			);
		},
		get rasterUrl() {
			return rasterUrl;
		}
	};
}
