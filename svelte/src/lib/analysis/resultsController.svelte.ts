import { catalogMetricsQuery } from '#lib/api/metrics.js';
import type { LayerManifestEntry } from '#lib/api/layers.js';
import { resultValuesQuery } from '#lib/api/results.js';
import type { ValueColumns, ValueSummary } from '#lib/api/valuesTransport.js';
import type {
	ArtifactStatus,
	ProjectWorkspaceManifest,
	WorkspaceIndicatorDescriptor
} from '#lib/api/workspace.js';
import { HeldFrame } from '#lib/async/heldFrame.svelte.js';
import { choroplethScale, fixedScaleFor, scaleNote } from '#lib/choropleth/index.js';
import { overviewNoteKind } from '#lib/choropleth/overviewNote.js';
import {
	buildPickableMetrics,
	type PickableMetric
} from '#lib/components/analysis/indicatorModel.js';
import { paletteRamp } from '#lib/components/layers/palettes.js';
import * as msg from '#lib/paraglide/messages.js';
import { prefsStore } from '#lib/stores/preferences.svelte.js';
import { ResultsSelection } from '#lib/stores/resultsSelection.svelte.js';
import { SvelteMap } from 'svelte/reactivity';

type PublishedIndicators = Pick<
	ProjectWorkspaceManifest,
	'map_indicators' | 'city_indicators' | 'prepared_layers'
>;

export type ResultFrame = {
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

export interface AnalysisResultsController {
	readonly metrics: PickableMetric[];
	readonly selectedFamilyKey: string | null;
	readonly selectedMetric: PickableMetric | null;
	readonly selectedItem: WorkspaceIndicatorDescriptor | null;
	readonly indicatorStatus: ArtifactStatus;
	readonly hasCityIndicators: boolean;
	readonly indicatorVisible: boolean;
	readonly cityValue: {
		value: number;
		label: string;
		unitLabel: string;
		basisNote: string;
	} | null;
	readonly scale: ReturnType<typeof choroplethScale>;
	readonly frame: ResultFrame | null;
	readonly grainLayer: LayerManifestEntry | null;
	readonly bakedAttribute: string | null;
	/** True when the selected metric cannot be painted faithfully: it is not in the
	 *  tiles and the grid is too big to join, or blocks are on screen. */
	readonly paintUnavailable: boolean;
	readonly switching: boolean;
	readonly emptyBelow: number | null;
	readonly paintedGrain: 'grid_cell';
	readonly paintedLabel: string;
	readonly paintedUnit: string;
	readonly scaleCaveat: string | null;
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
	const selectedItem = $derived(selectedMetric?.paint?.item ?? null);
	const prepared = $derived(manifest()?.prepared_layers);
	const grain = 'grid_cell' as const;

	function selectFamily(key: string | null): void {
		const metric = key ? metricByKey.get(key) : null;
		selectedFamilyKey = metric?.key ?? null;
		if (metric?.paint)
			selection.selectMetric(metric.paint.item.slug, metric.paint.item.result_set_id);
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
		if (!selectedMetric) {
			selectFamily(metrics[0]?.key ?? null);
			return;
		}
		if (!selectedItem) {
			if (selection.selectedSlug) selection.clear();
			return;
		}
		if (selectedItem.result_set_id !== selection.selectedResultSetId) {
			selection.refreshResultSetId(selectedItem.result_set_id);
		}
	});

	const selectedLayer = $derived(
		(prepared?.items ?? []).find((layer) => layer.type_slug === grain) ?? null
	);
	const selectionIsBaked = $derived(
		!!selection.selectedSlug && !!selectedLayer?.baked_indicators?.includes(selection.selectedSlug)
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
	const cityValueQuery = resultValuesQuery(
		projectId,
		() => selectedMetric?.kpi?.item.result_set_id ?? null,
		() => false
	);

	$effect(() => {
		const resultSetId = selection.selectedResultSetId;
		const ready = !!selectedItem && valuesQuery.data?.resultSetId === resultSetId;
		heldFrame.sync(resultSetId, ready, () => ({
			item: selectedItem!,
			grain,
			columns: valuesQuery.data!
		}));
	});

	const frame = $derived(heldFrame.current);
	const grainLayer = $derived(
		(prepared?.items ?? []).find((layer) => layer.type_slug === (frame?.grain ?? grain)) ?? null
	);
	const bakedAttribute = $derived(
		frame?.item.slug && grainLayer?.baked_indicators?.includes(frame.item.slug)
			? frame.item.slug
			: null
	);
	const emptyBelow = $derived(frame?.item.slug === 'population_per_sqkm' ? 1 : null);
	const values = $derived.by(() => {
		if (!frame) return new Float64Array();
		return paintedValues(
			frame.columns.values,
			frame.columns.representation === 'summary' ? null : emptyBelow
		);
	});
	const paintedLabel = $derived(
		(frame
			? (metrics.find((metric) => metric.paint?.item.slug === frame.item.slug)?.label ??
				frame.item.name)
			: '') || ''
	);
	const paintedUnit = $derived(
		frame
			? (metrics.find((metric) => metric.paint?.item.slug === frame.item.slug)?.paint?.unitLabel ??
					'')
			: ''
	);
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
	const overviewKind = $derived(
		overviewNoteKind({
			nativeMinZoom: grainLayer?.native_min_zoom,
			mapZoom,
			baked: Boolean(bakedAttribute),
			aggregationMethod: frame?.item.aggregation_method
		})
	);
	const mapNote = $derived.by(() => {
		if (notInTiles) return msg.legend_not_in_tiles();
		if (overviewKind === null) return null;
		if (overviewKind === 'unbaked') return msg.legend_overview_unbaked();
		return overviewKind === 'pop_weighted'
			? msg.legend_overview_pop_weighted()
			: msg.legend_overview_averaged();
	});
	/** Nothing faithful to paint, so the map paints no-data: the metric is not in
	 *  the tiles, or one member cell's value would stand for a whole block. */
	const paintUnavailable = $derived(notInTiles || overviewKind === 'unbaked');
	const scaleCaveat = $derived(
		[
			fixed ? `Fixed ${fixed.domain[0]}–${fixed.domain[1]} scale` : null,
			frame?.columns.representation === 'summary'
				? null
				: scaleNote(scale, values, classification.classes),
			mapNote
		]
			.filter(Boolean)
			.join(' · ') || null
	);
	const cityValue = $derived.by(() => {
		const kpi = selectedMetric?.kpi;
		const data = cityValueQuery.data;
		if (!kpi || !data || data.resultSetId !== kpi.item.result_set_id) return null;
		const value = data.values.find(Number.isFinite);
		return value === undefined
			? null
			: {
					value,
					label: selectedMetric!.label,
					unitLabel: selectedMetric!.unitLabel,
					basisNote: kpi.basisNote
				};
	});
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
	// by itself once the new generation publishes — recomputed or from cache.
	let lastIndicatorStatus: typeof indicatorStatus | null = null;
	$effect(() => {
		const status = indicatorStatus;
		if (status === lastIndicatorStatus) return;
		lastIndicatorStatus = status;
		if (status === 'updating') heldFrame.reset();
	});

	return {
		get metrics() {
			return metrics;
		},
		get selectedFamilyKey() {
			return selectedMetric?.key ?? null;
		},
		get selectedMetric() {
			return selectedMetric;
		},
		get selectedItem() {
			return selectedItem;
		},
		get indicatorStatus() {
			return indicatorStatus;
		},
		get hasCityIndicators() {
			return (manifest()?.city_indicators.items?.length ?? 0) > 0;
		},
		get indicatorVisible() {
			return indicatorVisible;
		},
		get cityValue() {
			return cityValue;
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
		get paintUnavailable() {
			return paintUnavailable;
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
		get paintedLabel() {
			return paintedLabel;
		},
		get paintedUnit() {
			return paintedUnit;
		},
		get scaleCaveat() {
			return scaleCaveat;
		},
		selectFamily,
		setIndicatorVisible: (visible) => (indicatorVisible = visible),
		setMapZoom: (zoom) => (mapZoom = zoom)
	};
}
