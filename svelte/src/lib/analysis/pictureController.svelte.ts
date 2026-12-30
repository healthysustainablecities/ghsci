// The squares on the Analysis map, and all the page says of them. An access metric's are
// those of the view the reader has chosen, so the switch waits for that view as well.
import type { AccessController, LegendWords } from '#lib/analysis/accessController.svelte.js';
import type { AreasController } from '#lib/analysis/areasController.svelte.js';
import type {
	AnalysisResultsController,
	PaintFrame,
	ResultFrame
} from '#lib/analysis/resultsController.svelte.js';
import type { AccessAnswer, AccessMode } from '#lib/api/access.js';
import { useRasterTileJson } from '#lib/api/layers.js';
import { rasterReady } from '#lib/async/rasterReady.svelte.js';
import { foldClasses, percentText, type ClassTally } from '#lib/choropleth/index.js';
import type { PickableMetric } from '#lib/components/analysis/indicatorModel.js';
import { untrack } from 'svelte';

/** The legend's words for a metric read as it is. A unit that explains itself in
 *  brackets ("score (0 to 100)") is left to the information button. */
export const wordsOf = (name: string, unit: string): LegendWords => ({
	title: unit && !unit.includes('(') ? `${name} (${unit})` : name,
	fullName: name,
	...(unit.startsWith('%') && { formatUnit: percentText })
});

/** All the page says of the squares on the map. It is held whole: colours, title,
 *  shares and chart change together, once the next tiles are in. */
type Picture = {
	projectId: string;
	frame: ResultFrame;
	metric: PickableMetric | null;
	paint: PaintFrame;
	legend: LegendWords;
	/** The squares and residents per class of `paint`; null while unknown. */
	classes: ClassTally | null;
	counting: boolean;
	/** The access answer it is drawn from, for an access metric. */
	access: AccessAnswer | null;
};

const urlsOf = (paint: PaintFrame | undefined) =>
	[paint?.rasterUrl, paint?.noneUrl].filter((url) => url != null);

/** `byWalk`: whether an item is painted by its walking distance, its published raster
 *  then not waited for. Call during component init. */
export function createPictureController(
	projectId: () => string,
	results: AnalysisResultsController,
	access: AccessController,
	areas: AreasController,
	mode: () => AccessMode,
	byWalk: (item: ResultFrame['item']) => boolean
) {
	/** The squares of the reader's choice; null while the walking distance is on its way,
	 *  since the published ones would say something else. */
	const wanted = $derived.by<Picture | null>(() => {
		const { frame, paintFrame, paintedMetric, paintedLabel, paintedUnit, classes, classesPending } =
			results;
		const { paint, legend, reading } = access;
		if (!frame || !paintFrame) return null;
		const of = areas.published ? null : access.answer;
		if (!areas.published && mode() === 'distance' && reading) return null;
		const painted = (of && paint) || paintFrame;
		return {
			projectId: projectId(),
			frame,
			metric: paintedMetric,
			paint: painted,
			legend: (of && legend) || {
				...wordsOf(paintedLabel, paintedUnit),
				...(paintedMetric?.paint.sharedSquares && { gridNote: paintedMetric.paint.basisNote }),
				about: paintedMetric && {
					summary: paintedMetric.summary,
					detail: `${paintedUnit} · ${paintedMetric.paint.grainLabel}`,
					// Said once: a shared grid's note is on the legend itself.
					basis: paintedMetric.paint.sharedSquares ? undefined : paintedMetric.paint.basisNote
				}
			},
			classes: of ? of.view.classes && foldClasses(of.view.classes, painted.scale.breaks) : classes,
			counting: !of && classesPending,
			access: of
		};
	});
	let held = $state.raw<Picture | null>(null);
	const picture = $derived(results.frame && held?.projectId === projectId() ? held : wanted);
	const nextUrls = $derived.by(() => {
		const shown = urlsOf(picture?.paint);
		return urlsOf(wanted?.paint).filter((url) => !shown.includes(url));
	});
	const next = rasterReady(() => nextUrls);
	const paintedTileJsons = [
		useRasterTileJson(() => picture?.paint.rasterUrl ?? null),
		useRasterTileJson(() => picture?.paint.noneUrl ?? null)
	];
	const rasterFailed = $derived(paintedTileJsons.map((one) => one.failed).includes(true));
	const viewGone = $derived(rasterFailed && !!picture?.access?.view.exploratory);
	let committed: ResultFrame | null = null; // not reactive: read only by the effect below
	$effect(() => {
		const { frame, paintFrame, stagedFrame } = results;
		const ready = next.ready;
		// A new frame came with its tiles in: the controller has waited for them, but for a
		// walk's, which are waited for here.
		const arrived =
			!!frame && frame !== committed && wanted?.paint === paintFrame && !byWalk(frame.item);
		committed = frame;
		// Nothing is held under the areas: the squares are off the map. Nor a view whose
		// raster is gone, which the controller answers for.
		if (!frame || areas.published || viewGone) held = null;
		else if (wanted && (arrived || (ready && !(nextUrls.length && stagedFrame)))) held = wanted;
	});
	const stagedFrame = $derived(
		results.stagedFrame ?? (nextUrls.length ? (wanted?.paint ?? null) : null)
	);
	const tilesReady = (url: string) => {
		next.tilesReady(url);
		results.tilesReady(url);
	};
	// The metric still on screen, picked again: its raster is on the map, not staged there.
	$effect(() => {
		const url = results.stagedFrame?.rasterUrl;
		if (url && urlsOf(picture?.paint).includes(url)) untrack(() => results.tilesReady(url));
	});
	/** Another metric than the one on screen is on its way. */
	const switching = $derived(
		results.switching || (!!results.frame && picture?.frame.item.slug !== results.frame.item.slug)
	);

	return {
		/** What is on the map; null while there is nothing. */
		get current() {
			return picture;
		},
		/** The next squares, whose tiles the map loads unseen. */
		get staged() {
			return stagedFrame;
		},
		tilesReady,
		get switching() {
			return switching;
		},
		/** A raster of what is on the map could not be read. */
		get failed() {
			return rasterFailed;
		},
		/** The raster of what is on the map is not written yet. */
		get unwritten() {
			return !!picture && !urlsOf(picture.paint).length;
		},
		get label() {
			return picture?.metric?.label ?? picture?.frame.item.name ?? '';
		},
		get unit() {
			return picture?.metric?.paint.unitLabel ?? '';
		}
	};
}
