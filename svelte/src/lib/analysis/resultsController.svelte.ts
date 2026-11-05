import { browser } from '$app/env';
import { catalogMetricsQuery } from '#lib/api/metrics.js';
import type { LayerManifestEntry } from '#lib/api/layers.js';
import { resultClassesQuery, resultSummaryQuery } from '#lib/api/results.js';
import type { ClassCounts, ValueSummary } from '#lib/api/valuesTransport.js';
import type { ProjectWorkspaceManifest, WorkspaceIndicatorDescriptor } from '#lib/api/workspace.js';
import { HeldFrame } from '#lib/async/heldFrame.svelte.js';
import {
	choroplethScale,
	emptyBelowFor,
	fixedScaleFor,
	isCount,
	type ChoroplethScale
} from '#lib/choropleth/index.js';
import {
	buildPickableMetrics,
	type PickableMetric
} from '#lib/components/analysis/indicatorModel.js';
import { tileSourceUrls } from '#lib/components/layers/layerCatalog.js';
import { paletteRamp } from '#lib/components/layers/palettes.js';
import { prefsStore } from '#lib/stores/preferences.svelte.js';
import { ResultsSelection } from '#lib/stores/resultsSelection.svelte.js';
import { SvelteMap } from 'svelte/reactivity';

/** How long a switch to a new tile URL waits for its tiles before it commits
 *  anyway: the previous frame stays on screen, dimmed, until then. */
const SWAP_TIMEOUT_MS = 2_500;

type PublishedIndicators = Pick<
	ProjectWorkspaceManifest,
	'map_indicators' | 'city_indicators' | 'prepared_layers'
>;

/** Whether a layer's archive carries this exact result set. A slug alone is not
 *  enough: a rerun publishes new result sets before the archive is rebaked, and
 *  the old archive would paint the previous set's values under the new legend. */
function bakes(
	layer: LayerManifestEntry | null | undefined,
	slug: string | null | undefined,
	resultSetId: string | null | undefined
): boolean {
	const sets = slug ? layer?.baked_result_sets?.[slug] : undefined;
	return !!resultSetId && sets?.length === 1 && sets[0] === resultSetId;
}

type ResultFrame = {
	item: WorkspaceIndicatorDescriptor;
	grain: 'grid_cell';
	summary: ValueSummary;
	/** The tiles that carry this frame's values: the baked archive when it holds
	 *  exactly this result set, the dynamic route's `?indicator=` otherwise. */
	tiles: string[];
};

/** What one map source needs to paint a frame. Baked and dynamic tiles both carry
 *  the value as an attribute named by the slug, so this is the whole difference. */
export type PaintFrame = {
	tiles: string[];
	attribute: string;
	scale: ChoroplethScale;
	/** Floor below which a cell counts as empty, in the metric's units. */
	hideBelow: number | null;
};

/** A frame's tile identity; '' when it has no tiles. */
const urlOf = (tiles: string[]) => tiles[0] ?? '';

interface AnalysisResultsController {
	readonly metrics: PickableMetric[];
	readonly selectedFamilyKey: string | null;
	readonly indicatorVisible: boolean;
	readonly scale: ChoroplethScale;
	/** The committed frame's cells and people per class of `scale`; null until
	 *  counted, or when they could not be. */
	readonly classes: ClassCounts | null;
	/** Those counts are on their way. */
	readonly classesPending: boolean;
	readonly frame: ResultFrame | null;
	readonly grainLayer: LayerManifestEntry | null;
	/** The committed frame, as the map paints it. */
	readonly paintFrame: PaintFrame | null;
	/** The next frame, while its tiles differ from the committed one's: the map
	 *  loads them behind the visible surface and reports back through `tilesReady`. */
	readonly stagedFrame: PaintFrame | null;
	readonly switching: boolean;
	/** The selected metric's distribution could not be read, so nothing will paint. */
	readonly failed: boolean;
	readonly paintedGrain: 'grid_cell';
	/** The metric the committed frame paints — what the legend describes. */
	readonly paintedMetric: PickableMetric | null;
	readonly paintedLabel: string;
	readonly paintedUnit: string;
	selectFamily(key: string | null): void;
	setIndicatorVisible(visible: boolean): void;
	/** The map has every tile in view for `url` loaded behind the visible surface. */
	tilesReady(url: string): void;
}

/** Owns the complete indicator-result state machine: catalog resolution, selection,
 * the summary queries, atomic frame swaps (values AND the tiles carrying them), and
 * the single map scale.
 * Must be created during component initialisation because it registers effects and
 * TanStack observers. Dependencies are getters so project/manifest changes remain live. */
export function createAnalysisResultsController(
	projectId: () => string,
	manifest: () => PublishedIndicators | undefined
): AnalysisResultsController {
	const published = $derived([
		...(manifest()?.map_indicators.items ?? []),
		...(manifest()?.city_indicators.items ?? [])
	]);
	const metricsQuery = catalogMetricsQuery(() => published.length > 0);
	const metrics = $derived(buildPickableMetrics(metricsQuery.data?.items ?? [], published));
	const metricByKey = $derived(new SvelteMap(metrics.map((metric) => [metric.key, metric])));

	const selection = new ResultsSelection();
	const heldFrame = new HeldFrame<ResultFrame>();
	let selectedFamilyKey = $state<string | null>(null);
	let indicatorVisible = $state(true);
	let lastProjectId: string | null = null;
	/** Result sets a run is replacing; see the recompute effect below. */
	let replaced: string[] | null = null;

	const selectedMetric = $derived(
		metrics.find((metric) => metric.key === selectedFamilyKey) ?? null
	);
	const selectedItem = $derived(selectedMetric?.paint.item ?? null);
	const prepared = $derived(manifest()?.prepared_layers);
	const grain = 'grid_cell' as const;

	function selectFamily(key: string | null): void {
		const metric = key ? metricByKey.get(key) : null;
		selectedFamilyKey = metric?.key ?? null;
		if (metric) selection.selectMetric(metric.paint.item.slug, metric.paint.item.result_set_id);
		else {
			selection.clear();
			heldFrame.reset();
		}
	}

	$effect(() => {
		const id = projectId();
		if (id === lastProjectId) return;
		lastProjectId = id;
		selectedFamilyKey = null;
		replaced = null;
		selection.clear();
		heldFrame.reset();
	});

	$effect(() => {
		if (!selectedItem) {
			// Data preparation withdraws every metric while it re-publishes. The
			// reader's pick is kept, so the same metric repaints when they return.
			if (metrics.length) selectFamily(metrics[0].key);
			else {
				selection.clear();
				heldFrame.reset();
			}
			return;
		}
		// A recompute mints a new id for an unchanged slug, and the values endpoint
		// is keyed by id; after a withdrawal the slug is gone from the selection too.
		if (selectedItem.result_set_id !== selection.selectedResultSetId) {
			selection.selectMetric(selectedItem.slug, selectedItem.result_set_id);
		}
	});

	const selectedLayer = $derived(
		(prepared?.items ?? []).find((layer) => layer.type_slug === grain) ?? null
	);
	const summaryQuery = resultSummaryQuery(
		projectId,
		() => selection.selectedResultSetId,
		() => emptyBelowFor(selectedItem)
	);
	// The baked archive only when it carries exactly this result set; a rerun
	// publishes new sets before the archive is rebaked. Otherwise the dynamic route
	// serves the same attribute, so the paint is the same either way.
	const targetTiles = $derived.by(() => {
		const id = selection.selectedResultSetId;
		if (!browser || !selectedLayer || !id) return [];
		const baked = bakes(selectedLayer, selection.selectedSlug, id);
		return tileSourceUrls(
			selectedLayer,
			window.location.origin,
			prepared?.generation ?? null,
			baked ? null : id
		);
	});

	const frame = $derived(heldFrame.current);
	const grainLayer = $derived(
		(prepared?.items ?? []).find((layer) => layer.type_slug === (frame?.grain ?? grain)) ?? null
	);
	const emptyBelow = $derived(emptyBelowFor(frame?.item));
	const paintedMetric = $derived(
		frame ? (metrics.find((metric) => metric.paint.item.slug === frame.item.slug) ?? null) : null
	);
	const paintedLabel = $derived(paintedMetric?.label ?? frame?.item.name ?? '');
	const paintedUnit = $derived(paintedMetric?.paint.unitLabel ?? '');
	/** The one classification of a frame's summary: the legend's, and the map's. */
	function scaleOf(summary: ValueSummary | undefined, unit: string | null | undefined) {
		const fixed = fixedScaleFor(unit);
		const classification = fixed?.classification ?? prefsStore.prefs.classification;
		return choroplethScale(
			summary?.values ?? new Float64Array(),
			classification,
			paletteRamp(prefsStore.prefs.palette, classification.classes),
			fixed?.domain,
			isCount(unit)
		);
	}
	const scale = $derived(scaleOf(frame?.summary, frame?.item.unit));
	// Counted once the frame's scale is built: its breaks are what is counted.
	const classesQuery = resultClassesQuery(
		projectId,
		() => frame?.summary.resultSetId ?? null,
		() => scale.breaks,
		() => emptyBelow
	);
	const paintFrame = $derived<PaintFrame | null>(
		frame ? { tiles: frame.tiles, attribute: frame.item.slug, scale, hideBelow: emptyBelow } : null
	);

	// The selection's own frame, once its summary is in. While its tiles differ from
	// the committed frame's, the map loads them into the idle source and the commit
	// waits for them (or the timeout), so the switch never paints a blank map.
	const target = $derived.by(() => {
		const summary = summaryQuery.data;
		if (!selectedItem || summary?.resultSetId !== selection.selectedResultSetId) return null;
		return { item: selectedItem, summary, tiles: targetTiles };
	});
	const stagedFrame = $derived.by<PaintFrame | null>(() => {
		if (!target || !frame || !target.tiles.length || urlOf(target.tiles) === urlOf(frame.tiles))
			return null;
		return {
			tiles: target.tiles,
			attribute: target.item.slug,
			scale: scaleOf(target.summary, target.item.unit),
			hideBelow: emptyBelowFor(target.item)
		};
	});
	const stagedUrl = $derived(stagedFrame?.tiles[0] ?? null);
	let loadedUrl = $state<string | null>(null);
	let timedOutUrl = $state<string | null>(null);
	$effect(() => {
		const url = stagedUrl;
		loadedUrl = null;
		timedOutUrl = null;
		if (!url) return;
		const timer = setTimeout(() => (timedOutUrl = url), SWAP_TIMEOUT_MS);
		return () => clearTimeout(timer);
	});

	const indicatorStatus = $derived.by(() => {
		const statuses = [manifest()?.map_indicators.status, manifest()?.city_indicators.status];
		for (const status of ['updating', 'failed', 'stale', 'available'] as const) {
			if (statuses.includes(status)) return status;
		}
		return 'absent' as const;
	});
	// A run answers reads 409 while it owns the project database. That is a wait.
	const failed = $derived(!target && summaryQuery.isError && indicatorStatus !== 'updating');

	// A run is recomputing the indicators, so the frame on screen is showing
	// values that are being replaced. `HeldFrame` holds the last frame on
	// purpose — that is what makes switching METRIC seamless — but a recompute
	// is the other case its `reset` documents: a hard context change. Without
	// this the map keeps painting the previous generation's choropleth for the
	// whole run, which reads as a finished result rather than a stale one.
	//
	// Only the frame is dropped. `metrics` and the current selection survive, so
	// the picker does not empty underneath the user and the same metric repaints
	// by itself once the new generation publishes — recomputed or from cache.
	// While the run is updating, no set published before it paints: `replaced`
	// holds their ids. They are remembered from before the run, not read when it
	// starts, because data preparation withdraws every set first and the indicator
	// phase then lists the old ones again. A set from cache keeps its id, so it
	// waits for the run to settle; a set the run publishes mid-phase has a new id
	// and paints at once. A page opened mid-run takes the first sets it sees.
	let lastIndicatorStatus: typeof indicatorStatus | null = null;
	$effect(() => {
		const status = indicatorStatus;
		const resultSetId = selection.selectedResultSetId;
		const ids = published.map((item) => item.result_set_id);
		if (ids.length && (status !== 'updating' || !replaced)) replaced = ids;
		if (status !== lastIndicatorStatus) {
			// A set from cache keeps its id, so no new key asks again for a read the
			// run refused.
			if (lastIndicatorStatus === 'updating' && summaryQuery.isError) void summaryQuery.refetch();
			lastIndicatorStatus = status;
			if (status === 'updating') heldFrame.reset();
		}
		// Nothing is coming for this selection, so no frame is held waiting for it:
		// the previous metric must not go on painting under the one that was chosen.
		if (failed) heldFrame.reset();
		const url = urlOf(target?.tiles ?? []);
		// No tiles at all (no grid layer yet): nothing to wait for.
		const tilesIn =
			!frame || !url || url === urlOf(frame.tiles) || url === loadedUrl || url === timedOutUrl;
		const ready =
			!!target && tilesIn && !(status === 'updating' && replaced?.includes(resultSetId ?? ''));
		heldFrame.sync(resultSetId && `${resultSetId}|${url}`, ready, () => ({
			item: target!.item,
			grain,
			summary: target!.summary,
			tiles: target!.tiles
		}));
	});

	return {
		get metrics() {
			return metrics;
		},
		get selectedFamilyKey() {
			return selectedMetric?.key ?? null;
		},
		get indicatorVisible() {
			return indicatorVisible;
		},
		get scale() {
			return scale;
		},
		get classes() {
			return classesQuery.data ?? null;
		},
		get classesPending() {
			return classesQuery.isPending;
		},
		get frame() {
			return frame;
		},
		get grainLayer() {
			return grainLayer;
		},
		get paintFrame() {
			return paintFrame;
		},
		get stagedFrame() {
			return stagedFrame;
		},
		get switching() {
			return heldFrame.isStale;
		},
		get failed() {
			return failed;
		},
		get paintedGrain() {
			return frame?.grain ?? grain;
		},
		get paintedMetric() {
			return paintedMetric;
		},
		get paintedLabel() {
			return paintedLabel;
		},
		get paintedUnit() {
			return paintedUnit;
		},
		selectFamily,
		setIndicatorVisible: (visible) => (indicatorVisible = visible),
		tilesReady: (url) => {
			if (url === stagedUrl) loadedUrl = url;
		}
	};
}
