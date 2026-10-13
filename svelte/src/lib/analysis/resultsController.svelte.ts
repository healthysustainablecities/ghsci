import { catalogMetricsQuery } from '#lib/api/metrics.js';
import type { LayerManifestEntry } from '#lib/api/layers.js';
import { resultValuesQuery } from '#lib/api/results.js';
import type { ValueColumns, ValueSummary } from '#lib/api/valuesTransport.js';
import type { ProjectWorkspaceManifest, WorkspaceIndicatorDescriptor } from '#lib/api/workspace.js';
import { HeldFrame } from '#lib/async/heldFrame.svelte.js';
import { choroplethScale, fixedScaleFor } from '#lib/choropleth/index.js';
import {
	buildPickableMetrics,
	type PickableMetric
} from '#lib/components/analysis/indicatorModel.js';
import { paletteRamp } from '#lib/components/layers/palettes.js';
import { isAggregateAtZoom } from '#lib/components/map/aggregateZoom.js';
import { prefsStore } from '#lib/stores/preferences.svelte.js';
import { ResultsSelection } from '#lib/stores/resultsSelection.svelte.js';
import { SvelteMap } from 'svelte/reactivity';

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
	columns: ValueColumns | ValueSummary;
};

/** Pure classification input: map and legend must exclude exactly the
 * same non-finite/hidden values. Exported to lock that invariant in unit tests. */
export function paintedValues(values: ArrayLike<number>, emptyBelow: number | null): Float64Array {
	let count = 0;
	for (let index = 0; index < values.length; index += 1) {
		const value = values[index];
		if (Number.isFinite(value) && (emptyBelow == null || value >= emptyBelow)) count += 1;
	}
	const output = new Float64Array(count);
	let cursor = 0;
	for (let index = 0; index < values.length; index += 1) {
		const value = values[index];
		if (Number.isFinite(value) && (emptyBelow == null || value >= emptyBelow))
			output[cursor++] = value;
	}
	return output;
}

interface AnalysisResultsController {
	readonly metrics: PickableMetric[];
	readonly selectedFamilyKey: string | null;
	readonly indicatorVisible: boolean;
	readonly scale: ReturnType<typeof choroplethScale>;
	readonly frame: ResultFrame | null;
	readonly grainLayer: LayerManifestEntry | null;
	readonly bakedAttribute: string | null;
	/** Why the selected metric cannot be painted faithfully, or null when it can:
	 *  `tiles` — it is not in the tiles and the grid is too big to join; `zoom` —
	 *  overview blocks are on screen while its values are per cell. */
	readonly paintBlockedBy: 'zoom' | 'tiles' | null;
	readonly switching: boolean;
	readonly emptyBelow: number | null;
	readonly paintedGrain: 'grid_cell';
	/** The metric the committed frame paints — what the legend describes. */
	readonly paintedMetric: PickableMetric | null;
	readonly paintedLabel: string;
	readonly paintedUnit: string;
	selectFamily(key: string | null): void;
	setIndicatorVisible(visible: boolean): void;
	setMapZoom(zoom: number): void;
}

/** Owns the complete indicator-result state machine: catalog resolution, selection,
 * immutable values queries, atomic frame swaps, and the single map scale.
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
	let mapZoom = $state<number | null>(null);
	let lastProjectId: string | null = null;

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
	const selectionIsBaked = $derived(
		bakes(selectedLayer, selection.selectedSlug, selection.selectedResultSetId)
	);
	// ponytail: the whole-grid feature-state join runs only on a grid small enough
	// for the GeoJSON transport (GEOJSON_MAX_FEATURES, 15k cells). A bigger grid
	// shows a metric missing from its tiles in the legend and summary alone, until
	// the next run bakes it; ADR 0012 has the measurements. Upgrade path: an
	// `?indicator=` dynamic tile route, or a higher bake cap.
	const selectionJoins = $derived(!selectionIsBaked && selectedLayer?.transport === 'geojson');
	const valuesQuery = resultValuesQuery(
		projectId,
		() => selection.selectedResultSetId,
		() => selectionJoins,
		() => (selectionJoins ? 'columns' : 'summary'),
		() => (!selectionJoins && selection.selectedSlug === 'population_per_sqkm' ? 1 : null)
	);

	const frame = $derived(heldFrame.current);
	const grainLayer = $derived(
		(prepared?.items ?? []).find((layer) => layer.type_slug === (frame?.grain ?? grain)) ?? null
	);
	const bakedAttribute = $derived(
		frame && bakes(grainLayer, frame.item.slug, frame.item.result_set_id) ? frame.item.slug : null
	);
	const emptyBelow = $derived(frame?.item.slug === 'population_per_sqkm' ? 1 : null);
	const values = $derived.by(() => {
		if (!frame) return new Float64Array();
		return paintedValues(
			frame.columns.values,
			frame.columns.representation === 'summary' ? null : emptyBelow
		);
	});
	const paintedMetric = $derived(
		frame ? (metrics.find((metric) => metric.paint.item.slug === frame.item.slug) ?? null) : null
	);
	const paintedLabel = $derived(paintedMetric?.label ?? frame?.item.name ?? '');
	const paintedUnit = $derived(paintedMetric?.paint.unitLabel ?? '');
	const fixed = $derived(fixedScaleFor(frame?.item.unit));
	const classification = $derived(fixed?.classification ?? prefsStore.prefs.classification);
	const scale = $derived(
		choroplethScale(
			values,
			classification,
			paletteRamp(prefsStore.prefs.palette, classification.classes),
			fixed?.domain
		)
	);
	/** Not in the tiles and not joined: the frame is the metric's summary alone. */
	const notInTiles = $derived(frame?.columns.representation === 'summary' && !bakedAttribute);
	/** Nothing faithful to paint, so the map paints no-data: the metric is not in
	 *  the tiles, or the tiles show overview blocks and one member cell's value
	 *  would stand for a whole block. */
	const paintBlockedBy = $derived<'zoom' | 'tiles' | null>(
		notInTiles
			? 'tiles'
			: !bakedAttribute && isAggregateAtZoom(grainLayer?.native_min_zoom, mapZoom)
				? 'zoom'
				: null
	);
	const indicatorStatus = $derived.by(() => {
		const statuses = [manifest()?.map_indicators.status, manifest()?.city_indicators.status];
		for (const status of ['updating', 'failed', 'stale', 'available'] as const) {
			if (statuses.includes(status)) return status;
		}
		return 'absent' as const;
	});

	// A run is recomputing the indicators, so the frame on screen is showing
	// values that are being replaced. `HeldFrame` holds the last frame on
	// purpose — that is what makes switching METRIC seamless — but a recompute
	// is the other case its `reset` documents: a hard context change. Without
	// this the map keeps painting the previous generation's choropleth for the
	// whole run, which reads as a finished result rather than a stale one.
	//
	// Only the frame is dropped. `metrics` and the current selection survive, so
	// the picker does not empty underneath the user and the same metric repaints
	// by itself once the new generation publishes — recomputed or from cache. A
	// set from cache keeps its id, so the dropped id waits only while the run is
	// updating; a set the run publishes mid-phase has a new id and paints at once.
	let lastIndicatorStatus: typeof indicatorStatus | null = null;
	let dropped: string | null = null;
	$effect(() => {
		const status = indicatorStatus;
		const resultSetId = selection.selectedResultSetId;
		if (status !== lastIndicatorStatus) {
			lastIndicatorStatus = status;
			dropped = status === 'updating' ? resultSetId : null;
			if (status === 'updating') heldFrame.reset();
		}
		const ready =
			!!selectedItem &&
			valuesQuery.data?.resultSetId === resultSetId &&
			!(status === 'updating' && resultSetId === dropped);
		heldFrame.sync(resultSetId, ready, () => ({
			item: selectedItem!,
			grain,
			columns: valuesQuery.data!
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
		get frame() {
			return frame;
		},
		get grainLayer() {
			return grainLayer;
		},
		get paintBlockedBy() {
			return paintBlockedBy;
		},
		get bakedAttribute() {
			return bakedAttribute;
		},
		get switching() {
			return heldFrame.isStale;
		},
		get emptyBelow() {
			return emptyBelow;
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
		setMapZoom: (zoom) => (mapZoom = zoom)
	};
}
