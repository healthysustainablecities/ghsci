<script lang="ts">
	// The Results map: paints the selected metric's per-feature values as a
	// choropleth that participates in the map↔chart link. The values are JOINED
	// onto the layer geometry client-side (injected as a `__value` property), so the
	// same component renders any indicator — grid_cell grain as graduated polygons
	// (FillLayer), sample_point grain as graduated dots (CircleLayer) — sharing the
	// ONE ChoroplethScale the legend + histogram use. Reuses the shared basemap, the
	// AOI region depiction, and the choropleth colour expressions from paint.ts.
	import type * as GeoJSON from 'geojson';
	import type {
		Map as MlMap,
		MapLayerMouseEvent,
		LngLatLike,
		ExpressionSpecification,
		FilterSpecification,
		FillLayerSpecification,
		CircleLayerSpecification
	} from 'maplibre-gl';
	import {
		GeoJSONSource,
		FillLayer,
		LineLayer,
		CircleLayer,
		FeatureState,
		Popup
	} from 'svelte-maplibre-gl';
	import BaseMap from '$lib/components/map/BaseMap.svelte';
	import type { MapBbox } from '$lib/components/map/mapCamera';
	import AoiLayer from '$lib/components/map/AoiLayer.svelte';
	import { choroplethFillPaint, choroplethCirclePaint } from '$lib/components/explore/paint';
	import { type ChoroplethScale } from '$lib/choropleth';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import type { ResultsSelection } from '$lib/stores/resultsSelection.svelte';
	import FeatureTooltip from '$lib/components/map/FeatureTooltip.svelte';
	import ManifestLayers from '$lib/components/explore/ManifestLayers.svelte';
	import type { LayerManifestEntry } from '$lib/api/layers';
	import type { FeatureProps, TooltipDescriptor } from '$lib/components/map/tooltip';

	let {
		projectId,
		geojson,
		valueById,
		scale,
		grain,
		filterToValues = false,
		hideZeroValue = false,
		pending = false,
		metricLabel = 'Value',
		metricUnit = '',
		regionBounds = null,
		regionLoading = false,
		selection,
		manifestLayers = [],
		manifestVersion = null
	}: {
		projectId: string;
		geojson: GeoJSON.FeatureCollection | undefined;
		valueById: Record<string, number>;
		scale: ChoroplethScale;
		grain: 'grid_cell' | 'sample_point';
		filterToValues?: boolean;
		/** Hide zero-value cells (e.g. the population-density map hides empty cells:
		 *  0 density ⟺ 0 population). Display-only; the data keeps every cell. */
		hideZeroValue?: boolean;
		/** A newer metric is loading; dim the choropleth — the previous frame stays
		 *  painted until the new values arrive, then swaps. */
		pending?: boolean;
		metricLabel?: string;
		metricUnit?: string;
		/** The UNBUFFERED analysis region's bounds — the map frames exactly the
		 *  region it depicts (single stable target, so metric/grain switches never
		 *  move the camera). */
		regionBounds?: MapBbox | null;
		/** The region geometry is still being fetched (gates the reveal fallback). */
		regionLoading?: boolean;
		selection: ResultsSelection;
		/** Pipeline input/reference layers drawn UNDER the result surface, so a user
		 *  can overlay an input on an indicator without leaving the workspace. Empty
		 *  when the caller wants results alone. */
		manifestLayers?: (LayerManifestEntry & { visible: boolean })[];
		manifestVersion?: string | null;
	} = $props();

	const ATTR = '__value';
	// The result surface gets its OWN source + layer ids. They used to be bare
	// `${grain}:fill` etc, which collide with the manifest layer of the same slug —
	// `grid_cell` is both an input layer and the usual result grain — so MapLibre
	// threw "Layer already exists" and one of the two silently failed to render.
	const SRC = $derived(`result-${grain}`);
	const NO_PAINT_TRANSITION = { duration: 0, delay: 0 };
	type ValueRange = [number, number] | null;

	let map = $state<MlMap>();
	let hoveredId = $state<string | number | undefined>(undefined);
	let hoveredLngLat = $state<LngLatLike | null>(null);
	let hoveredProps = $state<FeatureProps | null>(null);

	// Join the per-feature values onto the geometry: each feature gets a `__value`
	// property (omitted when absent → the paint's no-data branch). Rebuilt only when
	// the geometry or the value map changes (a metric switch), not on hover/brush.
	const joined = $derived.by<GeoJSON.FeatureCollection | undefined>(() => {
		if (!geojson) return undefined;
		const features: GeoJSON.Feature[] = [];
		for (const f of geojson.features) {
			const id = String((f.properties as { _id?: unknown } | null)?._id ?? '');
			const v = valueById[id];
			if (v !== undefined && Number.isFinite(v)) {
				const props = f.properties ?? {};
				features.push({ ...f, properties: { ...props, [ATTR]: v } });
			} else if (!filterToValues) {
				features.push(f);
			}
		}
		return {
			...geojson,
			features
		};
	});

	// Only paint the choropleth once there are real values to colour by. With an
	// empty value set the shared scale collapses to a single class (the ramp's top
	// colour), which would flood the whole map one colour (e.g. yellow on Viridis)
	// while values are still loading — and bake that stale colour into the layer.
	// Gating here keeps the map on the basemap (+ loading overlay) until ready, then
	// creates the layer with the correct, loaded scale.
	const hasValues = $derived(Object.keys(valueById).length > 0);

	const zoomScaling = $derived(prefsStore.prefs.zoomScaling);

	// PERF + UX: the active range changes on every pointer move, and a data-driven
	// opacity repaints the whole layer on each change. The map keeps a latest-only
	// copy of the range (`mapRange`) that is flushed once per animation frame; the
	// chart keeps reading the live range so it stays instant. Cancelling the pending
	// frame on every newer change means fast hover/brush gestures never paint stale
	// intermediate bins after the cursor has already moved on.
	let mapRange = $state<ValueRange>(null);
	let pendingRange: ValueRange = null;
	let rafId = 0;
	const sameRange = (a: ValueRange, b: ValueRange) =>
		(a === null && b === null) || (!!a && !!b && a[0] === b[0] && a[1] === b[1]);
	const flushRange = () => {
		rafId = 0;
		if (!sameRange(pendingRange, mapRange)) {
			mapRange = pendingRange ? [pendingRange[0], pendingRange[1]] : null;
		}
	};

	$effect(() => {
		const range = selection.activeRange;
		pendingRange = range;
		// Any newer change supersedes a pending apply — only the latest wins.
		if (rafId) cancelAnimationFrame(rafId);
		rafId = requestAnimationFrame(flushRange);
	});
	$effect(() => () => {
		if (rafId) cancelAnimationFrame(rafId);
	});

	// fill/circle opacity: dim cells outside the active value range; a hovered
	// feature is always fully opaque. This expression changes on every chart
	// hover/brush, so it is pushed imperatively into MapLibre below rather than
	// flowing through Svelte component props.
	function rangeOpacityExpr(r: ValueRange, dim = 1): ExpressionSpecification {
		const val: ExpressionSpecification = ['to-number', ['get', ATTR]] as ExpressionSpecification;
		const inRange: number | ExpressionSpecification = r
			? ([
					'case',
					['all', ['>=', val, r[0]], ['<=', val, r[1]]],
					0.85 * dim,
					0.1 * dim
				] as unknown as ExpressionSpecification)
			: 0.85 * dim;
		return [
			'case',
			['boolean', ['feature-state', 'hover'], false],
			dim,
			inRange
		] as unknown as ExpressionSpecification;
	}

	function setRangeOpacity(
		layerId: string,
		prop: 'circle-opacity' | 'fill-opacity',
		opacity: ExpressionSpecification
	): void {
		if (!map?.getLayer(layerId)) return;
		map.setPaintProperty(layerId, `${prop}-transition`, NO_PAINT_TRANSITION);
		map.setPaintProperty(layerId, prop, opacity);
	}

	const fillBase = $derived(choroplethFillPaint(ATTR, scale, 0.85, zoomScaling));
	const fillPaint = $derived<FillLayerSpecification['paint']>(fillBase.fill);
	const circlePaint = $derived<CircleLayerSpecification['paint']>(
		choroplethCirclePaint(ATTR, scale, 0.85, 4, zoomScaling)
	);

	// Display-only filter: on the population-density map, hide 0-value (0-population)
	// cells (0 density ⟺ 0 population). `undefined` = show every cell.
	const mapFilter = $derived<FilterSpecification | undefined>(
		hideZeroValue ? ['>', ['to-number', ['get', ATTR]], 0] : undefined
	);
	const tooltipDescriptor = $derived<TooltipDescriptor>({
		title: metricLabel,
		fields: [
			{
				key: ATTR,
				label: 'Value',
				format: (value) => {
					const n = Number(value);
					if (!Number.isFinite(n)) return 'No data';
					const formatted = n.toLocaleString(undefined, {
						maximumFractionDigits: Math.abs(n) < 10 ? 2 : 0
					});
					return metricUnit ? `${formatted} ${metricUnit}` : formatted;
				},
				placeholder: 'No data'
			}
		]
	});

	$effect(() => {
		if (!map) return;
		const layerId = grain === 'sample_point' ? `${SRC}:circle` : `${SRC}:fill`;
		const prop = grain === 'sample_point' ? 'circle-opacity' : 'fill-opacity';
		// Dim the whole choropleth while a newer metric loads (we're showing the
		// previous frame); reading `pending` here re-applies opacity when it flips.
		const opacity = rangeOpacityExpr(mapRange, pending ? 0.45 : 1);
		if (map.getLayer(layerId)) {
			setRangeOpacity(layerId, prop, opacity);
			return;
		}
		const id = requestAnimationFrame(() => {
			setRangeOpacity(layerId, prop, opacity);
		});
		return () => cancelAnimationFrame(id);
	});

	function onMove(e: MapLayerMouseEvent) {
		const f = e.features?.[0];
		if (!f) return;
		hoveredId = f.id;
		hoveredLngLat = e.lngLat;
		hoveredProps = (f.properties ?? {}) as FeatureProps;
		const v = f.properties?.[ATTR];
		selection.setHoveredValue(typeof v === 'number' ? v : null);
		if (map) map.getCanvas().style.cursor = 'pointer';
	}
	function onLeave() {
		hoveredId = undefined;
		hoveredLngLat = null;
		hoveredProps = null;
		selection.setHoveredValue(null);
		if (map) map.getCanvas().style.cursor = '';
	}
</script>

<BaseMap
	bind:map
	contentBounds={regionBounds}
	autoFit
	reveal
	fitKey={projectId}
	loading={regionLoading}
	showFitControl
	showStyleControl
>
	<!-- Inputs first: lower in the draw order, so the indicator surface paints on
		 top of the context it was computed from. -->
	{#if manifestLayers.length}
		<ManifestLayers
			{projectId}
			{map}
			layers={manifestLayers}
			version={manifestVersion}
			showAoiBuffer={false}
			suppressTooltip={hoveredId != null}
		/>
	{/if}

	{#if joined && hasValues}
		<!-- promoteId='_id' makes the feature uuid the MapLibre feature id so the
			 feature-state hover key matches the values join key. -->
		<GeoJSONSource id={SRC} data={joined} promoteId="_id">
			{#if grain === 'sample_point'}
				<CircleLayer
					id={`${SRC}:circle`}
					paint={circlePaint}
					onmousemove={onMove}
					onmouseleave={onLeave}
				/>
			{:else}
				<FillLayer
					id={`${SRC}:fill`}
					paint={fillPaint}
					filter={mapFilter}
					onmousemove={onMove}
					onmouseleave={onLeave}
				/>
				<LineLayer id={`${SRC}:outline`} paint={fillBase.outline} filter={mapFilter} />
			{/if}
		</GeoJSONSource>
	{/if}

	<!-- Region boundary only (no buffer halo — we frame + draw the unbuffered
		 analysis region). When manifest layers are supplied they carry their own
		 `region` entry, so this would double-draw it. -->
	{#if !manifestLayers.some((l) => l.type_slug === 'region' && l.visible)}
		<AoiLayer {projectId} showBuffer={false} />
	{/if}

	{#if hoveredId != null}
		{#key `${SRC}:${hoveredId}`}
			<FeatureState source={SRC} id={hoveredId} state={{ hover: true }} />
		{/key}
	{/if}
	{#if hoveredLngLat && hoveredProps}
		<Popup
			lnglat={hoveredLngLat}
			closeButton={false}
			closeOnClick={false}
			offset={12}
			class="ghsci-tooltip-popup"
		>
			<FeatureTooltip
				descriptor={tooltipDescriptor}
				properties={hoveredProps}
				fallbackTitle={metricLabel}
			/>
		</Popup>
	{/if}
</BaseMap>
