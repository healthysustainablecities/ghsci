// How a reader explores the access metric on the map: within a walking distance, or as
// that distance itself. The first is kept per project and destination in localStorage
// (never in the config), starting at the published threshold. Every figure is the access
// view's and carries what it was read at, so an old share is never shown for a new distance.
import {
	accessAnswerQuery,
	accessScope,
	rasterUrl,
	type AccessAnswer,
	type AccessMode
} from '#lib/api/access.js';
import { lastFailure } from '#lib/api/lastFailure.svelte.js';
import type { PaintFrame } from '#lib/analysis/resultsController.svelte.js';
import { useRasterTileJson } from '#lib/api/layers.js';
import { isHeldByRun } from '#lib/api/queryClient.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import {
	PERCENT_BREAKS,
	percentText,
	walkingBars,
	walkingLegend,
	walkingScale,
	walkReading,
	type ChoroplethScale
} from '#lib/choropleth/index.js';
import { CLASSES, scaleColours } from '#lib/colours/index.js';
import type GraduatedLegend from '#lib/components/layers/GraduatedLegend.svelte';
import * as msg from '#lib/paraglide/messages.js';
import { ACCESS_THRESHOLD_PREFIX } from '#lib/stores/resetAll.js';
import { formatNumber } from '#lib/utils.js';
import { useQueryClient } from '@tanstack/svelte-query';
import type { ComponentProps } from 'svelte';

export const ACCESS_STEP_M = 50;
export const MIN_THRESHOLD_M = 100;

const SHARE_SCALE: ChoroplethScale = {
	breaks: [...PERCENT_BREAKS],
	colors: scaleColours('access', CLASSES),
	min: 0,
	max: 100
};

/** What the legend says of the squares: the short title with its unit, what a value is,
 *  and what the colours, or their absence, leave unsaid. */
export type LegendWords = Pick<
	ComponentProps<typeof GraduatedLegend>,
	'title' | 'fullName' | 'about' | 'notes' | 'format' | 'formatUnit'
>;

export interface AccessController {
	/** The distance the control holds; null until the published one is read. */
	readonly value: number | null;
	/** The latest answer, with the view and the distance it was read at; it lags the ones
	 *  asked for while a read is on its way. Its classes are per share within a distance,
	 *  per bar of the chart (`walkingBars`) by distance. */
	readonly answer: AccessAnswer | null;
	/** `answer` when it is the one asked for, else null (still reading). */
	readonly current: AccessAnswer | null;
	/** The view asked for is on its way, with nothing yet to say that it will not come:
	 *  no failure, and no run holding the project. */
	readonly reading: boolean;
	/** The last read failed; `value` went back to the answered distance, if it was of one. */
	readonly failed: boolean;
	/** Asks again for what `failed` is about. */
	retry(): void;
	set(metres: number): void;
	/** The legend's words for the answer; null where they are the indicator's own. */
	readonly legend: LegendWords | null;
	/** The answer's squares; those whose walk is past the search are the ones without a
	 *  result. Null while the published raster stands. */
	readonly paint: PaintFrame | null;
}

/** Null for a gradual score: it is no share of anything within the distance. */
function legendOf({ mode, threshold, view }: AccessAnswer): LegendWords | null {
	const blank = msg.about_blank_squares();
	if (mode === 'distance') {
		const words = walkingLegend(view);
		return { ...words, notes: [blank, ...words.notes] };
	}
	if (view.published.scoring !== 'binary') return null;
	const distance = `${formatNumber(threshold)} m`;
	const destination = view.destination_indefinite;
	return {
		title: msg.access_legend_within({ distance }),
		fullName: msg.access_legend_within_full({ distance, destination }),
		about: { summary: msg.access_about_within({ distance, destination }) },
		notes: [blank],
		formatUnit: percentText
	};
}

/** `key`: the destination of the access metric on the map, or null. `version`: the
 *  published results; new ones are read anew. `areas`: the user's areas are on the map,
 *  so their figures are read too. Call during component init. */
export function createAccessController(
	input: () => {
		projectId: string;
		key: string | null;
		version: string | null;
		areas: boolean;
		mode: AccessMode;
	}
): AccessController {
	const queryClient = useQueryClient();
	const slot = $derived.by(() => {
		const { projectId, key } = input();
		return key && `${ACCESS_THRESHOLD_PREFIX}${projectId}:${key}`;
	});
	/** Another destination's answer, or another run's, is never shown for this one. A query
	 *  can still hold it in the moment its input changes. */
	const scope = $derived(slot && accessScope(input()));
	const ours = (found: AccessAnswer | null | undefined) =>
		found && found.scope !== scope ? undefined : found;

	// Read first: it says where the control starts and how far it goes.
	const publishedQuery = accessAnswerQuery(() => ({
		...input(),
		mode: 'within',
		threshold: null,
		breaks: PERCENT_BREAKS
	}));
	const publishedAnswer = $derived(ours(publishedQuery.data));
	const limits = $derived(publishedAnswer?.view ?? null);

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
	/** The view to read: the walking distance only once the search it is counted up to is known. */
	const asked = $derived(
		input().mode === 'distance' && limits
			? { mode: 'distance' as const, threshold: null, breaks: walkingBars(limits.horizon_m) }
			: {
					mode: 'within' as const,
					threshold: value === limits?.published.threshold_m ? null : value,
					breaks: PERCENT_BREAKS
				}
	);
	const query = accessAnswerQuery(() => ({ ...input(), ...asked }));
	const found = $derived(ours(query.data));
	/** The squares of `answer`, or null: the published ones, or the areas on the map. */
	function paintOf(answer: AccessAnswer | null | undefined): PaintFrame | null {
		const { projectId, areas } = input();
		// At the published distance the view's squares are the published ones.
		if (!answer || areas || !answer.view.exploratory) return null;
		const { raster_key, distance_raster_key, no_result_raster_key, horizon_m } = answer.view;
		return answer.mode === 'distance'
			? {
					rasterUrl: rasterUrl(projectId, distance_raster_key),
					noneUrl: rasterUrl(projectId, no_result_raster_key),
					scale: walkingScale(horizon_m),
					transparentBelow: null,
					format: walkReading(horizon_m)
				}
			: {
					rasterUrl: rasterUrl(projectId, raster_key),
					scale: SHARE_SCALE,
					transparentBelow: null
				};
	}
	// The server prunes old view rasters: a view whose raster is gone is no answer. It is
	// read again, which writes the raster, and only then is the raster asked for again:
	// once per reading, also when a run holds that reading back for a while.
	const askedPaint = $derived(paintOf(found));
	const rasters = [() => askedPaint?.rasterUrl ?? null, () => askedPaint?.noneUrl ?? null].map(
		(url) => ({ url, tileJson: useRasterTileJson(url) })
	);
	const gone = $derived(rasters.map(({ tileJson }) => tileJson.failed).includes(true));
	const rastersIn = $derived(
		!rasters.map(({ url, tileJson }) => !url() || !!tileJson.data).includes(false)
	);
	let tried: { urls: string; answer: AccessAnswer } | null = null; // read only by the effect below
	/** The reading whose raster was gone again. */
	let abandoned = $state.raw<AccessAnswer | null>(null);
	const lost = $derived(gone && abandoned === found);
	$effect(() => {
		const answer = found;
		const addresses = rasters.flatMap(({ url }) => url() ?? []);
		if (!gone || !answer) return;
		const urls = addresses.join(' ');
		if (tried?.urls === urls && tried.answer === answer) return;
		const readAgain = tried?.urls === urls;
		tried = { urls, answer };
		if (!readAgain) return void query.refetch();
		void Promise.all(
			addresses.map((url) => queryClient.resetQueries({ queryKey: queryKeys.rasterTileJson(url) }))
		).then(() => (abandoned = answer));
	});
	// Kept while another one is read, or held back by a run (409).
	let last = $state.raw<AccessAnswer | null>(null);
	$effect(() => {
		if (found && rastersIn) last = found;
	});
	const answer = $derived((gone ? null : found) ?? ours(last) ?? publishedAnswer ?? null);
	const current = $derived(
		answer?.mode === asked.mode && (asked.mode === 'distance' || answer.threshold === value)
			? answer
			: null
	);

	/** The distance that could not be read; the control then goes back to the answered
	 *  one. The stored one stays, to be asked for at the next visit. */
	let refused = $state<{ scope: string; metres: number } | null>(null);
	$effect(() => {
		if (
			asked.mode === 'distance' ||
			!slot ||
			!scope ||
			!(query.isError || lost) ||
			(found && !gone) ||
			!answer ||
			value === null
		)
			return;
		if (!lost && isHeldByRun(query.error)) return;
		refused = { scope, metres: value };
		chosen = { slot, metres: answer.threshold };
	});
	const publishedFailure = lastFailure(publishedQuery);
	const failure = lastFailure(query);
	const failed = $derived(
		(asked.mode === 'distance'
			? !current && (lost || (failure.current !== null && !isHeldByRun(failure.current)))
			: refused !== null && refused.scope === scope && refused.metres !== value) ||
			(!limits && publishedFailure.current !== null && !isHeldByRun(publishedFailure.current))
	);

	const reading = $derived.by(() => {
		// All of them first: a query tells only of the fields that were read.
		const answers = [publishedAnswer, found];
		const refusals = [publishedFailure.current, failure.current];
		return (
			!!scope &&
			!current &&
			!lost &&
			answers.every((answer) => answer !== null) &&
			refusals.every((refusal) => refusal === null)
		);
	});

	const paint = $derived(paintOf(answer));
	const legend = $derived(answer && legendOf(answer));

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
		get reading() {
			return reading;
		},
		get failed() {
			return failed;
		},
		retry() {
			if (!limits) void publishedQuery.refetch();
			else if (asked.mode === 'distance') void query.refetch();
			else if (refused) {
				// A raster given up on is asked for anew.
				tried = null;
				abandoned = null;
				this.set(refused.metres);
			}
		},
		set(metres) {
			if (!slot) return;
			refused = null;
			chosen = { slot, metres };
			localStorage.setItem(slot, String(metres));
		},
		get legend() {
			return legend;
		},
		get paint() {
			return paint;
		}
	};
}
