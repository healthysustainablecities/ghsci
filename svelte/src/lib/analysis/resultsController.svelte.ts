import { lastFailure } from '#lib/api/lastFailure.svelte.js';
import { projectMetricsQuery, savedDisplay } from '#lib/api/metrics.js';
import { isHeldByRun } from '#lib/api/queryClient.js';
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
import { mapRamp } from '#lib/components/layers/palettes.js';
import { rangeOfMetric, scaleOfMetric } from '#lib/colours/index.js';
import { prefsStore } from '#lib/stores/preferences.svelte.js';
import { projectStore } from '#lib/stores/project.svelte.js';
import { ResultsSelection } from '#lib/stores/resultsSelection.svelte.js';
import { SvelteMap } from 'svelte/reactivity';

/** How long a switch waits for the next raster's tiles before it commits anyway: the
 *  previous frame stays on screen, dimmed, until then. */
const SWAP_TIMEOUT_MS = 2_500;

type PublishedIndicators = Pick<ProjectWorkspaceManifest, 'map_indicators' | 'city_indicators'>;

type ResultFrame = {
	item: WorkspaceIndicatorDescriptor;
	summary: ValueSummary;
};

/** What the map needs to paint a frame: the result set's value raster and how to
 *  class it. */
export type PaintFrame = {
	/** The raster's TileJSON; null until its file is written (then the map says
	 *  the result is not on the map yet). */
	rasterUrl: string | null;
	scale: ChoroplethScale;
	/** Floor below which a cell counts as empty, in the metric's units. */
	transparentBelow: number | null;
};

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
	/** The committed frame, as the map paints it. */
	readonly paintFrame: PaintFrame | null;
	/** The next frame, while its raster is another than the committed one's: the map
	 *  loads its tiles unseen and reports back through `tilesReady`. */
	readonly stagedFrame: PaintFrame | null;
	readonly switching: boolean;
	/** The selected metric's distribution could not be read, so nothing will paint. */
	readonly failed: boolean;
	/** The metrics' names could not be read, so there is none to choose. */
	readonly listFailed: boolean;
	/** The metric the committed frame paints — what the legend describes. */
	readonly paintedMetric: PickableMetric | null;
	readonly paintedLabel: string;
	readonly paintedUnit: string;
	selectFamily(key: string | null): void;
	setIndicatorVisible(visible: boolean): void;
	/** The map can show the raster of `url`. */
	tilesReady(url: string): void;
}

/** Owns the complete indicator-result state machine: catalog resolution, selection,
 * the summary queries, atomic frame swaps (values AND the raster carrying them), and
 * the single map scale.
 * Must be created during component initialisation because it registers effects and
 * TanStack observers. Dependencies are getters so project/manifest changes remain live. */
export function createAnalysisResultsController(
	projectId: () => string,
	manifest: () => PublishedIndicators | undefined,
	/** The `?metric=` of the address: a metric key to open on, or null. */
	requestedMetric: () => string | null = () => null
): AnalysisResultsController {
	const published = $derived([
		...(manifest()?.map_indicators.items ?? []),
		...(manifest()?.city_indicators.items ?? [])
	]);
	const metricsQuery = projectMetricsQuery(() => ({
		projectId: projectId(),
		savedDisplay: savedDisplay(projectStore.lastSavedJson),
		enabled: published.length > 0
	}));
	const metricsFailure = lastFailure(metricsQuery);
	const listFailed = $derived(
		published.length > 0 && !metricsQuery.data && !!metricsFailure.current
	);
	const metrics = $derived(buildPickableMetrics(metricsQuery.data?.items ?? [], published));
	const metricByKey = $derived(new SvelteMap(metrics.map((metric) => [metric.key, metric])));

	const selection = new ResultsSelection();
	const heldFrame = new HeldFrame<ResultFrame>();
	let selectedFamilyKey = $state<string | null>(null);
	let indicatorVisible = $state(true);
	let lastProjectId: string | null = null;
	/** The `?metric=` link already acted on; a new link is a new request, the same
	 *  one is never re-applied after the reader picks another metric. */
	let appliedRequest: string | null = null;
	/** Result sets a run is replacing; see the recompute effect below. */
	let replaced: string[] | null = null;

	const selectedMetric = $derived(
		metrics.find((metric) => metric.key === selectedFamilyKey) ?? null
	);
	const selectedItem = $derived(selectedMetric?.paint.item ?? null);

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
		appliedRequest = null;
		replaced = null;
		selection.clear();
		heldFrame.reset();
	});

	$effect(() => {
		const requested = requestedMetric();
		if (requested !== appliedRequest && metrics.length) {
			appliedRequest = requested;
			// An unknown key falls through to the default below.
			if (requested && metricByKey.has(requested)) {
				selectFamily(requested);
				return;
			}
		}
		if (!selectedItem) {
			// Data preparation withdraws every metric while it re-publishes. The
			// reader's pick is kept, so the same metric repaints when they return.
			// Open on the first metric the list shows; a hidden one is still
			// pickable from a link, never the default.
			if (metrics.length)
				selectFamily((metrics.find((m) => m.display === 'shown') ?? metrics[0]).key);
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

	const summaryQuery = resultSummaryQuery(
		projectId,
		() => selection.selectedResultSetId,
		() => emptyBelowFor(selectedItem)
	);
	const frame = $derived(heldFrame.current);
	const metricOf = (frame: ResultFrame | null) =>
		metrics.find((metric) => metric.paint.item.slug === frame?.item.slug) ?? null;
	const paintedMetric = $derived(metricOf(frame));
	const paintedLabel = $derived(paintedMetric?.label ?? frame?.item.name ?? '');
	const paintedUnit = $derived(paintedMetric?.paint.unitLabel ?? '');
	/** The one scale of a frame: the legend's, and the map's. */
	function scaleOf(frame: ResultFrame | null): ChoroplethScale {
		const unit = frame?.item.unit;
		// The frame's own metric: the next frame is painted while another is on screen.
		const { key = '', topic = '' } = metricOf(frame) ?? {};
		const fixed = fixedScaleFor(unit, rangeOfMetric(key));
		const classification = fixed?.classification ?? prefsStore.prefs.classification;
		return {
			...choroplethScale(
				frame?.summary.values ?? new Float64Array(),
				classification,
				mapRamp(prefsStore.prefs, scaleOfMetric(key, topic), classification.classes),
				fixed?.domain,
				isCount(unit)
			),
			...fixed?.ends
		};
	}
	const paintOf = (frame: ResultFrame): PaintFrame => ({
		rasterUrl: frame.item.raster_url ?? null,
		scale: scaleOf(frame),
		transparentBelow: emptyBelowFor(frame.item)
	});
	const paintFrame = $derived(frame && paintOf(frame));

	const scale = $derived(paintFrame?.scale ?? scaleOf(null));
	// Counted once the frame's scale is built: its breaks are what is counted.
	const classesQuery = resultClassesQuery(
		projectId,
		() => frame?.summary.resultSetId ?? null,
		() => scale.breaks,
		() => paintFrame?.transparentBelow ?? null
	);
	// The selection's own frame, once its summary is in. While its raster is not the
	// committed frame's, the commit waits for its tiles (or the timeout), so the switch
	// never paints a blank map, and the legend changes with it.
	const target = $derived.by(() => {
		const summary = summaryQuery.data;
		if (!selectedItem || summary?.resultSetId !== selection.selectedResultSetId) return null;
		return { item: selectedItem, summary };
	});
	const stagedFrame = $derived.by<PaintFrame | null>(() => {
		const url = target?.item.raster_url;
		if (!target || !url || !paintFrame?.rasterUrl || url === paintFrame.rasterUrl) return null;
		return paintOf(target);
	});
	const stagedUrl = $derived(stagedFrame?.rasterUrl ?? null);
	/** The staged raster that is loaded, or has had its time. */
	let showable = $state<string | null>(null);
	$effect(() => {
		const url = stagedUrl;
		showable = null;
		if (!url) return;
		const timer = setTimeout(() => (showable = url), SWAP_TIMEOUT_MS);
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
	const summaryFailure = lastFailure(summaryQuery);
	const failed = $derived(
		!target &&
			!!summaryFailure.current &&
			!isHeldByRun(summaryFailure.current) &&
			indicatorStatus !== 'updating'
	);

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
			lastIndicatorStatus = status;
			if (status === 'updating') heldFrame.reset();
		}
		// Nothing is coming for this selection, so no frame is held waiting for it:
		// the previous metric must not go on painting under the one that was chosen.
		if (failed) heldFrame.reset();
		// The raster's address joins the key: a set whose file is written after it
		// first painted paints again with it.
		const url = target?.item.raster_url ?? '';
		const ready =
			!!target &&
			(!stagedUrl || stagedUrl === showable) &&
			!(status === 'updating' && replaced?.includes(resultSetId ?? ''));
		heldFrame.sync(resultSetId && `${resultSetId}|${url}`, ready, () => ({
			item: target!.item,
			summary: target!.summary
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
			// Right after a switch the counts can still be the last metric's.
			const counts = classesQuery.data;
			return counts?.resultSetId === frame?.summary.resultSetId ? (counts ?? null) : null;
		},
		get classesPending() {
			return classesQuery.isPending;
		},
		get frame() {
			return frame;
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
		get listFailed() {
			return listFailed;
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
			if (url === stagedUrl) showable = url;
		}
	};
}
