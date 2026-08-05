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
		FillLayerSpecification,
		LineLayerSpecification,
		CircleLayerSpecification
	} from 'maplibre-gl';
	import { browser } from '$app/environment';
	import {
		VectorTileSource,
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
	import {
		tileSourceUrls,
		sourceZoomRange,
		resolveLayerStyle
	} from '$lib/components/explore/layerCatalog';
	import { ensurePmtilesProtocol } from '$lib/components/explore/pmtilesProtocol';
	import { syncFeatureValues } from './featureValues';
	import { choroplethOpacityExpr, type ValueRange } from './choroplethOpacity';
	import { type ChoroplethScale } from '$lib/choropleth';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import type { ResultsSelection } from '$lib/stores/resultsSelection.svelte';
	import FeatureTooltip from '$lib/components/map/FeatureTooltip.svelte';
	import ManifestLayers from '$lib/components/explore/ManifestLayers.svelte';
	import type { LayerManifestEntry } from '$lib/api/layers';
	import type { FeatureProps, TooltipDescriptor } from '$lib/components/map/tooltip';

	let {
		projectId,
		grainLayer,
		valueById,
		scale,
		grain,
		hideBelowValue = null,
		pending = false,
		metricLabel = 'Value',
		metricUnit = '',
		regionBounds = null,
		regionLoading = false,
		regionFetchable = true,
		regionFallback = false,
		regionFallbackGeometry = null,
		selection,
		manifestLayers = [],
		manifestVersion = null
	}: {
		projectId: string;
		/** The manifest entry for the grain being painted — the source of the tile
		 *  URLs and zoom range. `null` before the manifest resolves; the surface
		 *  simply doesn't mount until it arrives. */
		grainLayer: LayerManifestEntry | null;
		valueById: Record<string, number>;
		scale: ChoroplethScale;
		grain: 'grid_cell' | 'sample_point';
		/** Hide zero-value cells (e.g. the population-density map hides empty cells:
		 *  0 density ⟺ 0 population). Display-only; the data keeps every cell. */
		/** Floor below which a cell counts as empty, in the metric's units. */
		hideBelowValue?: number | null;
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
		/** False while the project DB is held by a subprocess — the geojson endpoint
		 *  409s then, so the AOI layer must not ask. Reaches BOTH region draws: the
		 *  manifest's own entry (via ManifestLayers, the path that actually fetches
		 *  during a rebuild) and the stand-in below. */
		regionFetchable?: boolean;
		/** Draw the stand-in boundary. TRUE only when the manifest carries no `region`
		 *  entry — with one, the Input layers checkbox is the single control over the
		 *  boundary and this must stay off, or unchecking it would draw here instead. */
		regionFallback?: boolean;
		/** Boundary to draw when the real region geojson can't be fetched, so a
		 *  rebuild still shows where the study area is. */
		regionFallbackGeometry?: GeoJSON.Geometry | null;
		selection: ResultsSelection;
		/** Pipeline input/reference layers drawn UNDER the result surface, so a user
		 *  can overlay an input on an indicator without leaving the workspace. Empty
		 *  when the caller wants results alone. */
		manifestLayers?: (LayerManifestEntry & { visible: boolean })[];
		manifestVersion?: string | null;
	} = $props();

	// The metric's value per feature lives in feature-state under this key, attached
	// by `syncFeatureValues` — never as a geometry property, so switching metric
	// never touches the tiles.
	const ATTR = 'v';
	const VALUE_REF = { kind: 'state', key: ATTR } as const;
	// The result surface gets its OWN source + layer ids. They used to be bare
	// `${grain}:fill` etc, which collide with the manifest layer of the same slug —
	// `grid_cell` is both an input layer and the usual result grain — so MapLibre
	// threw "Layer already exists" and one of the two silently failed to render.
	// ManifestLayers' sources are `mvt-${slug}`, and its `sourceToSlug` strips only a
	// leading `mvt-`, so this prefix maps to itself and matches no manifest layer.
	const SRC = $derived(`result-mvt-${grain}`);
	const NO_PAINT_TRANSITION = { duration: 0, delay: 0 };

	const tiles = $derived(
		browser && grainLayer ? tileSourceUrls(grainLayer, window.location.origin, manifestVersion) : []
	);
	const zoom = $derived(grainLayer ? sourceZoomRange(grainLayer) : { minzoom: 0, maxzoom: 14 });

	let map = $state<MlMap>();
	let hoveredId = $state<string | number | undefined>(undefined);
	let hoveredLngLat = $state<LngLatLike | null>(null);
	let hoveredProps = $state<FeatureProps | null>(null);

	// Join the metric's values onto the tiled geometry as feature-state. The tiles
	// carry the feature uuid as their `id` property (promoted below), which is the
	// same key `/values` returns — so the join needs no geometry in hand at all.
	// Replaces a rebuild of the whole FeatureCollection + `setData()`, which made
	// MapLibre re-tile every feature in the worker on each metric click even though
	// the geometry was identical.
	let applied: { src: string; values: Record<string, number> } = { src: '', values: {} };
	$effect(() => {
		const m = map;
		const src = SRC;
		const values = valueById;
		if (!m) return;

		let frame = 0;
		const stop = () => {
			if (frame) cancelAnimationFrame(frame);
			frame = 0;
		};
		const apply = () => {
			// The source is added in a microtask by svelte-maplibre-gl, and a style
			// swap re-adds it; wait rather than dropping the values on the floor.
			if (!m.getSource(src)) {
				frame = requestAnimationFrame(apply);
				return;
			}
			syncFeatureValues(m, src, grain, applied.src === src ? applied.values : {}, values);
			applied = { src, values };
		};
		apply();

		// A basemap switch usually diffs the style and keeps our source (and its
		// state) intact — but MapLibre falls back to a full rebuild whenever the diff
		// fails, which drops every feature-state and floods the map with the no-data
		// colour. Re-apply from scratch on any style load.
		const onStyleLoad = () => {
			applied = { src: '', values: {} };
			apply();
		};
		m.on('style.load', onStyleLoad);
		// The retry loop is the one thing in here that can outlive its map, and a
		// removed map is not inert: `getSource` reads through `map.style`, which
		// `remove()` clears, so a frame landing after teardown throws
		// "Cannot read properties of undefined (reading 'getSource')" rather than
		// returning undefined and waiting politely. Teardown normally cancels it, so
		// this covers the case teardown does not reach — the map going away while
		// this effect is still alive.
		m.on('remove', stop);
		return () => {
			stop();
			m.off('style.load', onStyleLoad);
			m.off('remove', stop);
		};
	});

	if (browser) ensurePmtilesProtocol();

	// Only paint the choropleth once there are real values to colour by. With an
	// empty value set the shared scale collapses to a single class (the ramp's top
	// colour), which would flood the whole map one colour (e.g. yellow on Viridis)
	// while values are still loading — and bake that stale colour into the layer.
	// Gating here keeps the map on the basemap (+ loading overlay) until ready, then
	// creates the layer with the correct, loaded scale.
	const hasValues = $derived(Object.keys(valueById).length > 0);

	const zoomScaling = $derived(prefsStore.prefs.zoomScaling);

	// The indicator surface sits ON TOP of the input layer of the same grain, so
	// styling that layer and seeing nothing change is indistinguishable from a
	// broken control — the edit did apply, to a layer this one covers. Both read
	// the same per-layer entry, so the panel's one control governs both surfaces.
	//
	// SIZE and OPACITY only. Colour stays graduated: this layer's whole job is to
	// encode the metric, and a flat colour would erase the thing being shown (the
	// palette is its colour control). The catalog defaults for `grid_cell` and
	// `sample_point` are exactly the values that used to be hardcoded here, so
	// with no override this is a no-op.
	const grainStyle = $derived(resolveLayerStyle(grain, undefined, prefsStore.prefs));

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

	// Opacity carries EVERY visibility rule, because a layer `filter` cannot read
	// feature-state — filters are evaluated in the worker, which has no state. So
	// what used to be a filter (hide no-value features, hide zero-population cells)
	// is an opacity-0 branch here, alongside the range dim and the hover override.
	//
	// Order matters: the has-a-value test must come FIRST, because `['to-number',
	// null]` is 0 and a feature with no value would otherwise be treated as zero.
	//
	// It rides the paint props rather than being pushed imperatively after mount. It
	// used to be imperative, to keep chart hover/brush off the component graph — but
	// the push raced layer creation, and a VECTOR source creates its layers a frame
	// later than a GeoJSON one did, so the single retry could miss and the layer kept
	// the plain 0.85 from `choroplethFillPaint`. Visible result: every zero-population
	// cell painted on the density map. `mapRange` is already rAF-coalesced, so this
	// re-derives no more often than the imperative version pushed.
	// Dim the whole choropleth while a newer metric loads (we're showing the previous
	// frame). The OUTLINE takes the same expression at full base opacity: it used to
	// be hidden by the layer `filter`, and without that it would draw a mesh of
	// hairlines over cells whose fill is invisible.
	const dim = $derived(pending ? 0.45 : 1);
	const fillOpacity = $derived(
		choroplethOpacityExpr({
			attr: ATTR,
			range: mapRange,
			dim,
			base: grainStyle.opacity,
			hideBelow: hideBelowValue
		})
	);
	const outlineOpacity = $derived(
		choroplethOpacityExpr({ attr: ATTR, range: mapRange, dim, base: 1, hideBelow: hideBelowValue })
	);

	const fillBase = $derived(choroplethFillPaint(VALUE_REF, scale, grainStyle.opacity, zoomScaling));
	const fillPaint = $derived<FillLayerSpecification['paint']>({
		...fillBase.fill,
		'fill-opacity': fillOpacity,
		'fill-opacity-transition': NO_PAINT_TRANSITION
	});
	const outlinePaint = $derived<LineLayerSpecification['paint']>({
		...fillBase.outline,
		'line-opacity': outlineOpacity,
		'line-opacity-transition': NO_PAINT_TRANSITION
	});
	const circlePaint = $derived<CircleLayerSpecification['paint']>({
		...choroplethCirclePaint(VALUE_REF, scale, grainStyle.opacity, grainStyle.size, zoomScaling),
		'circle-opacity': fillOpacity,
		'circle-opacity-transition': NO_PAINT_TRANSITION
	});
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

	function onMove(e: MapLayerMouseEvent) {
		const f = e.features?.[0];
		// The value lives in feature-state now, and an invisible feature still
		// hit-tests: the tiles carry every cell, including buffer-ring ones outside
		// the reporting scope that `/values` omits, plus empty-population cells when
		// `hideBelowValue` is set. Treat those as a miss, or the tooltip lights up over
		// nothing AND `suppressTooltip` silences the input layer underneath.
		const v = (f?.state as { [k: string]: unknown } | undefined)?.[ATTR];
		const value = typeof v === 'number' && Number.isFinite(v) ? v : null;
		if (!f || value === null || (hideBelowValue != null && value < hideBelowValue)) {
			onLeave();
			return;
		}
		hoveredId = f.id;
		hoveredLngLat = e.lngLat;
		// Synthesised so the tooltip contract (a properties bag keyed by ATTR) is
		// unchanged — `tooltip.ts` and `FeatureTooltip` need no knowledge of state.
		hoveredProps = { [ATTR]: value } as FeatureProps;
		selection.setHoveredValue(value);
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
			{regionFetchable}
			{regionFallbackGeometry}
			suppressTooltip={hoveredId != null}
		/>
	{/if}

	<!-- Keyed on the grain so the source, its layers and the FeatureState mount and
		 unmount as ONE unit. svelte-maplibre-gl freezes a source's id with untrack()
		 at mount, so without this a grain switch left the real source named for the
		 old grain while FeatureState addressed the new one — MapLibre then reported
		 "source does not exist" on an error channel nobody watches, and hover
		 silently stopped working until you switched back. -->
	{#key grain}
		{#if tiles.length && hasValues}
			<!-- Geometry is the SAME immutable archive the input layers read, addressed
				 by `?v=<build version>`; only the values change per metric. promoteId
				 lifts the tile feature's `id` property (the feature uuid, written by the
				 FlatGeobuf export) to the MapLibre feature id, which is what both the
				 value join and the hover key address. -->
			<VectorTileSource
				id={SRC}
				{tiles}
				minzoom={zoom.minzoom}
				maxzoom={zoom.maxzoom}
				promoteId={{ [grain]: 'id' }}
			>
				{#if grain === 'sample_point'}
					<CircleLayer
						id={`${SRC}:circle`}
						sourceLayer={grain}
						paint={circlePaint}
						onmousemove={onMove}
						onmouseleave={onLeave}
					/>
				{:else}
					<FillLayer
						id={`${SRC}:fill`}
						sourceLayer={grain}
						paint={fillPaint}
						onmousemove={onMove}
						onmouseleave={onLeave}
					/>
					<LineLayer id={`${SRC}:outline`} sourceLayer={grain} paint={outlinePaint} />
				{/if}
			</VectorTileSource>
		{/if}

		{#if hoveredId != null}
			{#key `${SRC}:${hoveredId}`}
				<FeatureState source={SRC} sourceLayer={grain} id={hoveredId} state={{ hover: true }} />
			{/key}
		{/if}
	{/key}

	<!-- The boundary STAND-IN, for a project whose manifest has no `region` entry —
		 before the first run, or while one is being rebuilt. Nothing to toggle then,
		 so the draft preview keeps the study area on screen.
		 It used to render whenever the manifest's region entry was not visible, which
		 meant unchecking Region in Input layers merely handed the boundary to this
		 path instead of hiding it. The indicator surface and the region are
		 independent things; the input layer is the one control over the boundary. -->
	{#if regionFallback}
		<AoiLayer
			{projectId}
			showBuffer={false}
			enabled={regionFetchable}
			fallbackGeometry={regionFallbackGeometry}
		/>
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
