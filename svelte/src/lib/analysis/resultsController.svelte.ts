import { projectAttributionQuery } from '#lib/api/attribution.js';
import { lastFailure } from '#lib/api/lastFailure.svelte.js';
import { projectMetricsQuery, savedDisplay } from '#lib/api/metrics.js';
import { statusOf } from '#lib/api/submit.js';
import { isHeldByRun } from '#lib/api/queryClient.js';
import { resultClassesQuery, resultSummaryQuery } from '#lib/api/results.js';
import type { ClassCounts, ValueSummary } from '#lib/api/valuesTransport.js';
import type { ProjectWorkspaceManifest, WorkspaceIndicatorDescriptor } from '#lib/api/workspace.js';
import { HeldFrame } from '#lib/async/heldFrame.svelte.js';
import { rasterReady } from '#lib/async/rasterReady.svelte.js';
import {
	classedScale,
	emptyBelowFor,
	fixedScaleFor,
	isCount,
	yesNoScale,
	type ChoroplethScale
} from '#lib/choropleth/index.js';
import {
	buildPickableMetrics,
	type PickableMetric
} from '#lib/components/analysis/indicatorModel.js';
import { rangeOfMetric, scaleColours, scaleOfMetric } from '#lib/colours/index.js';
import { projectStore } from '#lib/stores/project.svelte.js';
import { distributionQueries } from './distribution.svelte.js';

type PublishedIndicators = Pick<
	ProjectWorkspaceManifest,
	| 'map_indicators'
	| 'city_indicators'
	| 'prepared_layers'
	| 'project_id'
	| 'active_workflow_id'
	| 'indicator_reads_paused'
>;

export type ResultFrame = {
	item: WorkspaceIndicatorDescriptor;
	city: WorkspaceIndicatorDescriptor | null;
	summary: ValueSummary;
};

/** What the map needs to paint a frame: the result set's value raster and how to
 *  class it. */
export type PaintFrame = {
	/** The raster's TileJSON; null until its file is written (then the map says
	 *  the result is not on the map yet). */
	rasterUrl: string | null;
	/** The TileJSON of the squares without a result, painted in the last colour. */
	noneUrl?: string | null;
	scale: ChoroplethScale;
	/** Floor below which a cell counts as empty, in the metric's units. */
	transparentBelow: number | null;
	/** How a value reads, unit included; by default in the metric's unit. */
	format?: (value: number) => string;
};

export interface AnalysisResultsController {
	readonly metrics: PickableMetric[];
	readonly selectedFamilyKey: string | null;
	readonly indicatorVisible: boolean;
	/** The committed frame's cells and people per class of its scale; null until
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
	readonly refreshing: boolean;
	/** The selected metric's distribution could not be read, so nothing will paint. */
	readonly failed: boolean;
	/** The metrics' names could not be read, so there is none to choose. */
	readonly listFailed: boolean;
	/** The metric chosen, which the map may still be waiting for. */
	readonly selectedLabel: string;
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
	requestedMetric: () => string | null = () => null,
	/** Whether a metric is read another way than by its own raster, which its frame then
	 *  does not wait for: who paints it waits for what it paints. */
	readOtherwise: (item: WorkspaceIndicatorDescriptor) => boolean = () => false
): AnalysisResultsController {
	// Observe the map's credits without issuing a second request.
	const credits = projectAttributionQuery(
		projectId,
		() => manifest()?.prepared_layers.generation ?? null,
		true
	);
	const heldFrame = new HeldFrame<ResultFrame>();
	// Only the already painted result can bridge a worker lock. A cold tab,
	// withdrawal or missing credits must never reconstruct a publication.
	const paused = $derived.by(() => {
		const w = manifest();
		const generation = w?.prepared_layers.generation;
		return (
			w?.indicator_reads_paused &&
			w.active_workflow_id &&
			w.project_id === projectId() &&
			generation &&
			w.prepared_layers.status === 'available' &&
			w.map_indicators.status === 'updating' &&
			!w.map_indicators.items?.length &&
			credits.isSuccess
		);
	});
	const previous = $derived(paused ? heldFrame.current : null);
	const published = $derived(
		previous
			? [previous.item, ...(previous.city ? [previous.city] : [])]
			: [...(manifest()?.map_indicators.items ?? []), ...(manifest()?.city_indicators.items ?? [])]
	);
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
	const listed = (key: string | null) => metrics.some((metric) => metric.key === key);

	let selectedFamilyKey = $state<string | null>(null);
	let indicatorVisible = $state(true);
	/** The `?metric=` link already acted on; a new link is a new request, the same
	 *  one is never re-applied after the reader picks another metric. */
	let appliedRequest: string | null = null;

	const selectedMetric = $derived(
		metrics.find((metric) => metric.key === selectedFamilyKey) ?? null
	);
	const selectedItem = $derived(selectedMetric?.paint.item ?? null);
	/** A recompute mints a new id for the same metric. */
	const selectedResultSetId = $derived(selectedItem?.result_set_id ?? null);

	function selectFamily(key: string | null): void {
		selectedFamilyKey = listed(key) ? key : null;
		if (!selectedFamilyKey) heldFrame.reset();
	}

	$effect(() => {
		const requested = requestedMetric();
		if (requested !== appliedRequest && metrics.length) {
			appliedRequest = requested;
			// An unknown key falls through to the default below.
			if (listed(requested)) {
				selectFamily(requested);
				return;
			}
		}
		if (!selectedItem) {
			// Data preparation withdraws every metric while it re-publishes. The
			// reader's pick is kept, so the same metric repaints when they return.
			// Open on the first metric the list shows; a hidden one is still
			// pickable from a link, never the default.
			const first = metrics.find((m) => m.display === 'shown');
			if (first) selectFamily(first.key);
			else heldFrame.reset();
		}
	});

	const summaryQuery = resultSummaryQuery(
		projectId,
		() => selectedResultSetId,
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
		const { key = '', topic = '', paint } = metricOf(frame) ?? {};
		const ramp = (classes: number) => scaleColours(scaleOfMetric(key, topic), classes);
		if (paint?.answers) return yesNoScale(ramp, paint.answers);
		return classedScale(
			frame?.summary.values ?? new Float64Array(),
			fixedScaleFor(unit, rangeOfMetric(key)),
			ramp,
			{ whole: isCount(unit) }
		);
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
	// Both ids must come from the same publication, even while the next run is active.
	const city = $derived.by(() => {
		if (previous) return previous.city;
		const distribution = selectedItem?.distribution;
		const items = manifest()?.city_indicators.items;
		if (!distribution || !items) return null;
		return (
			items.find((item) => item.slug === distribution.target?.share_slug) ??
			items.find((item) => item.slug === distribution.city_slug) ??
			null
		);
	});
	const target = $derived.by(() => {
		if (previous) return previous;
		const summary = summaryQuery.data;
		if (!selectedItem || summary?.resultSetId !== selectedResultSetId) return null;
		return { item: selectedItem, summary, city };
	});
	const stagedFrame = $derived.by<PaintFrame | null>(() => {
		const url = target?.item.raster_url;
		if (!target || !url || !paintFrame?.rasterUrl || url === paintFrame.rasterUrl) return null;
		return readOtherwise(target.item) ? null : paintOf(target);
	});
	const stagedUrl = $derived(stagedFrame?.rasterUrl ?? null);
	// Warm the same query keys that the legend and distribution will read.
	// A slow auxiliary read must not hold back the map beyond the tile deadline.
	const replacing = $derived(!!frame && frame.item.slug === selectedItem?.slug);
	const pending = $derived(replacing && stagedUrl ? target : null);
	const {
		counts: histogram,
		figure: region,
		limits
	} = distributionQueries(projectId, () => (pending?.city ? pending : null));
	const legend = resultClassesQuery(
		projectId,
		() => pending?.summary.resultSetId ?? null,
		() => stagedFrame?.scale.breaks ?? [],
		() => stagedFrame?.transparentBelow ?? null
	);
	const staged = rasterReady(
		() => (stagedUrl ? [stagedUrl] : []),
		() =>
			!pending ||
			(legend.data?.resultSetId === pending.summary.resultSetId &&
				(!pending.city || region.data?.resultSetId === pending.city.result_set_id) &&
				(!limits().length || histogram.data?.resultSetId === pending.summary.resultSetId))
	);

	const summaryFailure = lastFailure(summaryQuery);
	const failed = $derived.by(() => {
		const error = summaryFailure.current;
		// A transient refetch failure doesn't invalidate the same published grid.
		return (
			!!error && !isHeldByRun(error) && (!target || [401, 403, 404].includes(statusOf(error) ?? 0))
		);
	});

	// Preparation withdraws the publication. An indicator-only run can still
	// advertise a complete, readable grid. A locked store lists no such grid.
	const context = $derived(JSON.stringify([projectId(), manifest()?.prepared_layers.generation]));
	let previousContext: string | undefined;
	// A full rebuild can list the old IDs again before its indicators settle.
	let rebuilding = false;
	$effect(() => {
		const current = manifest();
		const url = selectedItem?.raster_url;
		if (
			current?.prepared_layers.status === 'updating' ||
			(previousContext && previousContext !== context)
		)
			rebuilding = true;
		if (current?.map_indicators.status !== 'updating') rebuilding = false;
		if (context !== previousContext) {
			heldFrame.reset();
			previousContext = context;
		}
		if (
			!current ||
			!selectedResultSetId ||
			failed ||
			current.prepared_layers.status === 'updating' ||
			rebuilding
		) {
			heldFrame.reset();
			return;
		}
		if (previous) return;
		// The worker publishes the result IDs before writing their rasters.
		// Keep the last grid only for this metric until the next workspace poll.
		if (current.map_indicators.status === 'updating' && !url) {
			if (!replacing) heldFrame.reset();
			return;
		}
		heldFrame.sync(
			JSON.stringify([selectedResultSetId, url, city?.result_set_id]),
			!!target && staged.ready,
			() => target!
		);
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
			return heldFrame.isStale && !replacing;
		},
		get refreshing() {
			return replacing && (heldFrame.isStale || manifest()?.map_indicators.status === 'updating');
		},
		get failed() {
			return failed;
		},
		get listFailed() {
			return listFailed;
		},
		get selectedLabel() {
			return selectedMetric?.label ?? '';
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
		tilesReady: staged.tilesReady
	};
}
