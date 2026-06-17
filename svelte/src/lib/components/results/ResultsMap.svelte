<script lang="ts">
	// The Results map: paints the selected metric's per-feature values as a
	// choropleth that participates in the map↔chart link. The values are JOINED
	// onto the layer geometry client-side (injected as a `__value` property), so the
	// same component renders any indicator — grid_cell grain as graduated polygons
	// (FillLayer), sample_point grain as graduated dots (CircleLayer) — sharing the
	// ONE ChoroplethScale the legend + histogram use. Reuses the shared basemap, the
	// AOI region depiction, and the choropleth colour expressions from paint.ts.
	import 'maplibre-gl/dist/maplibre-gl.css';
	import type * as GeoJSON from 'geojson';
	import type {
		Map as MlMap,
		MapLayerMouseEvent,
		LngLatLike,
		ExpressionSpecification,
		FillLayerSpecification,
		CircleLayerSpecification
	} from 'maplibre-gl';
	import {
		MapLibre,
		GeoJSONSource,
		FillLayer,
		LineLayer,
		CircleLayer,
		FeatureState,
		Popup
	} from 'svelte-maplibre-gl';
	import { BASEMAP_STYLE_URL } from '$lib/components/map/basemap';
	import { featureCollectionBounds } from '$lib/components/map/bounds';
	import AoiLayer from '$lib/components/map/AoiLayer.svelte';
	import {
		choroplethFillPaint,
		choroplethCirclePaint,
		type ChoroplethScale
	} from '$lib/components/explore/paint';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import type { ResultsSelection } from '$lib/stores/resultsSelection.svelte';
	import FeatureTooltip from '$lib/components/map/FeatureTooltip.svelte';
	import type { FeatureProps, TooltipDescriptor } from '$lib/components/map/tooltip';

	let {
		projectId,
		geojson,
		valueById,
		scale,
		grain,
		filterToValues = false,
		metricLabel = 'Value',
		metricUnit = '',
		bbox = null,
		selection
	}: {
		projectId: string;
		geojson: GeoJSON.FeatureCollection | undefined;
		valueById: Record<string, number>;
		scale: ChoroplethScale;
		grain: 'grid_cell' | 'sample_point';
		filterToValues?: boolean;
		metricLabel?: string;
		metricUnit?: string;
		bbox?: [number, number, number, number] | null;
		selection: ResultsSelection;
	} = $props();

	const ATTR = '__value';
	let map = $state<MlMap>();
	let hoveredId = $state<string | number | undefined>(undefined);
	let hoveredLngLat = $state<LngLatLike | null>(null);
	let hoveredProps = $state<FeatureProps | null>(null);

	// Fit the camera ONCE, preferring the rendered DATA extent over the region
	// bbox: for large metros the study region spans far beyond the populated
	// cells, so a region-bbox fit leaves the data clustered in a corner. We fit
	// to the feature bounds as soon as the geometry loads (region bbox as the
	// fallback when geometry is empty/absent). The early-return without setting
	// `fitted` lets the effect re-run when `geojson` arrives, still firing once.
	let fitted = false;
	$effect(() => {
		if (!map || fitted) return;
		const target = featureCollectionBounds(filterToValues ? joined : geojson) ?? bbox;
		if (!target) return;
		map.fitBounds(
			[
				[target[0], target[1]],
				[target[2], target[3]]
			],
			{ padding: 40, maxZoom: 14, animate: false }
		);
		fitted = true;
	});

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
	// opacity repaints the whole layer on each change. The map tracks a value-deduped
	// copy of the range (`mapRange`); the chart keeps reading the live range so it
	// stays instant. How we apply it depends on the gesture:
	//   • brush DRAG wants live feedback → rAF-throttle (≤ one repaint/frame);
	//   • bar HOVER must NOT animate through every bar the cursor sweeps over → we
	//     DEBOUNCE it so the map only snaps to the value the cursor SETTLES on (the
	//     last one), skipping all intermediate hovered values;
	//   • clearing (mouseleave → null) applies promptly via rAF.
	let mapRange = $state<[number, number] | null>(null);
	let pendingRange: [number, number] | null = null;
	let rafId = 0;
	let hoverTimer: ReturnType<typeof setTimeout> | null = null;
	const HOVER_SETTLE_MS = 70;
	const sameRange = (a: [number, number] | null, b: [number, number] | null) =>
		(a === null && b === null) || (!!a && !!b && a[0] === b[0] && a[1] === b[1]);
	const flushRange = () => {
		if (!sameRange(pendingRange, mapRange)) {
			mapRange = pendingRange ? [pendingRange[0], pendingRange[1]] : null;
		}
	};

	$effect(() => {
		const range = selection.activeRange;
		const brushing = selection.brushedRange !== null;
		pendingRange = range;
		// Any newer change supersedes a pending apply — only the latest wins.
		if (rafId) cancelAnimationFrame(rafId);
		if (hoverTimer) clearTimeout(hoverTimer);
		rafId = 0;
		hoverTimer = null;
		if (brushing || range === null) {
			rafId = requestAnimationFrame(() => {
				rafId = 0;
				flushRange();
			});
		} else {
			hoverTimer = setTimeout(() => {
				hoverTimer = null;
				flushRange();
			}, HOVER_SETTLE_MS);
		}
	});
	$effect(() => () => {
		if (rafId) cancelAnimationFrame(rafId);
		if (hoverTimer) clearTimeout(hoverTimer);
	});

	// fill/circle opacity: dim cells outside the active value range; a hovered
	// feature is always fully opaque. This expression changes on every chart
	// hover/brush, so it is pushed imperatively into MapLibre below rather than
	// flowing through Svelte component props.
	function rangeOpacityExpr(r: [number, number] | null): ExpressionSpecification {
		const val: ExpressionSpecification = ['to-number', ['get', ATTR]] as ExpressionSpecification;
		const inRange: number | ExpressionSpecification = r
			? ([
					'case',
					['all', ['>=', val, r[0]], ['<=', val, r[1]]],
					0.85,
					0.1
				] as unknown as ExpressionSpecification)
			: 0.85;
		return [
			'case',
			['boolean', ['feature-state', 'hover'], false],
			1,
			inRange
		] as unknown as ExpressionSpecification;
	}

	const fillBase = $derived(choroplethFillPaint(ATTR, scale, 0.85, zoomScaling));
	const fillPaint = $derived<FillLayerSpecification['paint']>(fillBase.fill);
	const circlePaint = $derived<CircleLayerSpecification['paint']>(
		choroplethCirclePaint(ATTR, scale, 0.85, 4, zoomScaling)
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
		const layerId = grain === 'sample_point' ? `${grain}:circle` : `${grain}:fill`;
		const prop = grain === 'sample_point' ? 'circle-opacity' : 'fill-opacity';
		const opacity = rangeOpacityExpr(mapRange);
		if (map.getLayer(layerId)) {
			map.setPaintProperty(layerId, prop, opacity);
			return;
		}
		const id = requestAnimationFrame(() => {
			if (map?.getLayer(layerId)) map.setPaintProperty(layerId, prop, opacity);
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

<MapLibre
	bind:map
	style={BASEMAP_STYLE_URL}
	class="h-full w-full"
	center={[0, 20]}
	zoom={1}
	onerror={(e) => console.error('Map error:', e.error)}
>
	{#if joined && hasValues}
		<!-- promoteId='_id' makes the feature uuid the MapLibre feature id so the
			 feature-state hover key matches the values join key. -->
		<GeoJSONSource id={grain} data={joined} promoteId="_id">
			{#if grain === 'sample_point'}
				<CircleLayer
					id={`${grain}:circle`}
					paint={circlePaint}
					onmousemove={onMove}
					onmouseleave={onLeave}
				/>
			{:else}
				<FillLayer
					id={`${grain}:fill`}
					paint={fillPaint}
					onmousemove={onMove}
					onmouseleave={onLeave}
				/>
				<LineLayer id={`${grain}:outline`} paint={fillBase.outline} />
			{/if}
		</GeoJSONSource>
	{/if}

	<!-- Region boundary (canonical AOI depiction). -->
	<AoiLayer {projectId} />

	{#if hoveredId != null}
		{#key `${grain}:${hoveredId}`}
			<FeatureState source={grain} id={hoveredId} state={{ hover: true }} />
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
</MapLibre>

<style>
	:global(.ghsci-tooltip-popup) {
		pointer-events: none;
	}

	:global(.ghsci-tooltip-popup .maplibregl-popup-content) {
		background: transparent;
		padding: 0;
		border-radius: 0;
		box-shadow: none;
	}

	:global(.ghsci-tooltip-popup .maplibregl-popup-tip) {
		display: none;
	}
</style>
