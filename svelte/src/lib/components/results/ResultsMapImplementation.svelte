<script lang="ts">
	// The map implementation: paints the selected metric's per-feature values as a
	// choropleth that participates in the map↔chart link. The values are JOINED
	// onto the layer geometry client-side (injected as a `__value` property), so the
	// same component renders any indicator as graduated polygons (FillLayer) over the
	// grid — the portal's one map grain — sharing the ONE ChoroplethScale the legend
	// + histogram use. Reuses the shared basemap, the
	// AOI region depiction, and the choropleth colour expressions from paint.ts.
	import type * as GeoJSON from 'geojson';
	import type {
		Map as MlMap,
		MapLayerMouseEvent,
		VectorTileSource as MlVectorTileSource,
		LngLatLike,
		FillLayerSpecification,
		LineLayerSpecification
	} from 'maplibre-gl';
	import { browser } from '$app/environment';
	import { VectorTileSource, FillLayer, LineLayer, FeatureState, Popup } from 'svelte-maplibre-gl';
	import BaseMap from '$lib/components/map/BaseMap.svelte';
	import type { MapBbox } from '$lib/components/map/mapCamera';
	import AoiLayer from '$lib/components/map/AoiLayer.svelte';
	import { choroplethFillPaint } from '$lib/components/layers/paint';
	import {
		tileSourceUrls,
		sourceZoomRange,
		resolveLayerStyle
	} from '$lib/components/layers/layerCatalog';
	import { ensurePmtilesProtocol } from '$lib/components/layers/pmtilesProtocol';
	import { applyFeatureValues, clearFeatureValues } from './featureValues';
	import type { ValueRef } from '$lib/components/layers/paint';
	import type { ValueColumns, ValueSummary } from '$lib/api/valuesTransport';
	import { choroplethOpacityExpr, type ValueRange } from './choroplethOpacity';
	import { type ChoroplethScale } from '$lib/choropleth';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { formatNumber } from '$lib/utils';
	import { themeStore } from '$lib/stores/theme.svelte';
	import type { ResultsSelection } from '$lib/stores/resultsSelection.svelte';
	import FeatureTooltip from '$lib/components/map/FeatureTooltip.svelte';
	import ManifestLayers from '$lib/components/layers/ManifestLayers.svelte';
	import type { LayerManifestEntry } from '$lib/api/layers';
	import { isAggregateAtZoom } from '$lib/components/map/aggregateZoom';
	import type { FeatureProps, TooltipDescriptor } from '$lib/components/map/tooltip';

	let {
		projectId,
		grainLayer,
		columns,
		bakedAttribute = null,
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
		visible = true,
		manifestLayers = [],
		manifestVersion = null,
		dataAttributions = [],
		onZoom
	}: {
		projectId: string;
		/** The manifest entry for the grain being painted — the source of the tile
		 *  URLs and zoom range. `null` before the manifest resolves; the surface
		 *  simply doesn't mount until it arrives. */
		grainLayer: LayerManifestEntry | null;
		/** The metric's canonical columns, or its bounded distribution when values are
		 *  already baked into the tiles; `null` before the first metric loads. */
		columns: ValueColumns | ValueSummary | null;
		/** Tile attribute carrying this metric, when the archive baked it in.
		 *  Set ⇒ paint straight from the tile and attach NO feature-state: any
		 *  state change makes MapLibre rebuild per-vertex paint arrays on every
		 *  cached tile, which measured 4,726 ms and 16 freeze-frames over a
		 *  London zoom sequence against 1,062 ms and zero painting from the tile
		 *  (maplibre-gl-js#6633). The caller fetches only a bounded summary. */
		bakedAttribute?: string | null;
		scale: ChoroplethScale;
		grain: 'grid_cell';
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
		/** Paint the indicator surface at all. Off sets its layers to `visibility: none`
		 *  — the input layers underneath are then unobstructed, and nothing hit-tests
		 *  over them either, which an opacity-0 layer would still do. The SOURCE stays
		 *  mounted; see `hiddenWhenOff` for why unmounting it does not work. */
		visible?: boolean;
		/** Pipeline input/reference layers drawn UNDER the result surface, so a user
		 *  can overlay an input on an indicator without leaving the workspace. Empty
		 *  when the caller wants results alone. */
		manifestLayers?: (LayerManifestEntry & { visible: boolean })[];
		manifestVersion?: string | null;
		/** Source credit for the data on this map (ODbL for OpenStreetMap, plus
		 *  whatever each GTFS feed requires). Comes from the layers manifest, so
		 *  adding a source cannot silently drop its attribution. */
		dataAttributions?: string[];
		/** Live camera zoom, reported on load and after every zoom movement —
		 *  the legend uses it to say when overview blocks (z < native_min_zoom)
		 *  are on screen. Optional: headless/test hosts omit it. */
		onZoom?: (zoom: number) => void;
	} = $props();

	// The metric's value per feature lives in feature-state under this key, attached
	// by `applyFeatureValues` — never as a geometry property, so switching metric
	// never touches the tiles.
	const ATTR = 'v';
	// Painting from the tile's own attribute when the archive carries it, from
	// feature-state otherwise. `paint.ts` already models both.
	const VALUE_REF = $derived<ValueRef>(
		bakedAttribute ? { kind: 'property', key: bakedAttribute } : { kind: 'state', key: ATTR }
	);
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
	// same key the values columns carry — so the join needs no geometry in hand at
	// all. Replaces a rebuild of the whole FeatureCollection + `setData()`, which
	// made MapLibre re-tile every feature in the worker on each metric click even
	// though the geometry was identical.
	//
	// Driven by the BOUND SOURCE, not by the map plus a poll for the id: svelte-maplibre-gl
	// assigns `gridSource` once the source is really on the map and clears it on unmount, so
	// this effect re-runs on exactly the events that matter and needs no rAF retry (which had
	// to be cancelled on teardown AND on the map's own removal), and no `sourcedata` listener
	// (MapLibre fires none when a source is re-ADDED — measured).
	//
	// And keyed on the source OBJECT, never on its id: feature-state lives inside the source,
	// so a source that was destroyed and re-created has none, while an id-keyed cache would
	// report the same id + the same values, skip every write, and leave every cell with no
	// value — which the opacity expression paints as fully transparent. Hiding and re-showing
	// the surface did exactly that.
	//
	// Replacing a previous metric wipes the source layer's state wholesale instead
	// of diffing per id (O(1) against ~200 ms at metro scale) — which also clears
	// `hover`, so an active hover is re-set right after (one call).
	let gridSource = $state<MlVectorTileSource | undefined>();
	let applied: { source: unknown; columns: ValueColumns | null } = {
		source: null,
		columns: null
	};
	function paintColumns(m: MlMap, source: unknown, next: ValueColumns | null) {
		const samePainted = applied.source === source ? applied.columns : null;
		if (samePainted === next) return;
		if (samePainted !== null) {
			clearFeatureValues(m, SRC, grain);
			// A hover that survived a zoom-out (no mouseleave fires) must not be
			// re-applied onto an aggregate block: honour the same gate onMove does.
			if (hoveredId != null && isAggregateAtZoom(grainLayer?.native_min_zoom, m.getZoom())) {
				onLeave();
			} else if (hoveredId != null) {
				m.setFeatureState({ source: SRC, sourceLayer: grain, id: hoveredId }, { hover: true });
			}
		}
		// `ids` is null exactly when the sidecar was skipped, which is exactly when
		// `bakedAttribute` is set — but the null check is what the type demands, and
		// it is the honest guard: no ids, no join.
		if (next?.ids && !bakedAttribute) applyFeatureValues(m, SRC, grain, next.ids, next.values);
		applied = { source, columns: next };
		// State written before a source's first tiles land is replayed onto those tiles as
		// they arrive — and that replay schedules NO render. Without this the values are
		// right, the paint expression is right, and the surface still stays blank until
		// something unrelated repaints the map: a pan, a resize, a hover.
		m.triggerRepaint();
	}
	$effect(() => {
		const m = map;
		const next = columns?.representation === 'columns' ? columns : null;
		const source = gridSource;
		if (!m || !source) return;
		paintColumns(m, source, next);
	});

	// A basemap switch usually diffs the style and keeps our source (and its state) intact —
	// but MapLibre falls back to a full rebuild whenever the diff fails, which drops every
	// feature-state while handing back the SAME source object, so identity cannot see it.
	// Forget what was applied and let the effect above write it again.
	$effect(() => {
		const m = map;
		if (!m) return;
		const onStyleLoad = () => {
			const source = m.getSource(SRC);
			if (!source) {
				applied = { source: null, columns: null };
				return;
			}
			// Fresh style ⇒ fresh (empty) state: apply without a wipe.
			if (columns?.representation === 'columns' && columns.ids && !bakedAttribute)
				applyFeatureValues(m, SRC, grain, columns.ids, columns.values);
			applied = {
				source,
				columns: columns?.representation === 'columns' ? columns : null
			};
			m.triggerRepaint();
		};
		m.on('style.load', onStyleLoad);
		return () => m.off('style.load', onStyleLoad);
	});

	if (browser) ensurePmtilesProtocol();

	// Only paint the choropleth once there are real values to colour by. With an
	// empty value set the shared scale collapses to a single class (the ramp's top
	// colour), which would flood the whole map one colour (e.g. yellow on Viridis)
	// while values are still loading — and bake that stale colour into the layer.
	// Gating here keeps the map on the basemap (+ loading overlay) until ready, then
	// creates the layer with the correct, loaded scale. Finite entries, not ids:
	// the columns carry every scope feature, NaN-filled where the metric is silent.
	//
	// Baking does NOT relax this. It replaces the per-feature value LOOKUP (tile
	// property instead of feature-state), not the classification: `scale` is still
	// computed client-side from the fetched values, so a baked layer created before
	// they land gets the same degenerate single-class scale — which is what painted
	// all of London flat yellow on a reload that won the race.
	const hasValues = $derived((columns?.finiteCount ?? 0) > 0);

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
			attr: VALUE_REF,
			range: mapRange,
			dim,
			base: grainStyle.opacity,
			hideBelow: hideBelowValue
		})
	);
	const outlineOpacity = $derived(
		choroplethOpacityExpr({
			attr: VALUE_REF,
			range: mapRange,
			dim,
			base: 1,
			hideBelow: hideBelowValue
		})
	);

	const fillBase = $derived(
		choroplethFillPaint(VALUE_REF, scale, grainStyle.opacity, zoomScaling, themeStore.resolved)
	);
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
	// Hiding the surface hides its LAYERS; the source stays mounted. Unmounting the source
	// was the obvious reading of "off", and it does not work: MapLibre never re-requests
	// tiles for the re-added source (`isSourceLoaded` false, zero source features), so the
	// surface came back permanently blank — and it took every feature-state with it on the
	// way out. `visibility: none` is also excluded from hit-testing, which is the property
	// that made unmounting attractive in the first place.
	const hiddenWhenOff = $derived<{ visibility: 'visible' | 'none' }>({
		visibility: visible ? 'visible' : 'none'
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
					const formatted = formatNumber(n, {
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
		// Aggregate zooms: overview blocks reuse ONE member's real id, so a
		// per-cell hover would present that member's value as the block's. The
		// legend's overview note explains the aggregation; interaction waits
		// for native cells.
		if (map && isAggregateAtZoom(grainLayer?.native_min_zoom, map.getZoom())) {
			onLeave();
			return;
		}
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

	// Hiding the surface out from under the cursor fires no `mouseleave`, so the
	// hover would survive its own layer: a tooltip pinned over nothing, and a
	// FeatureState addressing a source that just unmounted — the "source does not
	// exist" channel nobody watches. Drop it with the layer.
	$effect(() => {
		if (!visible) onLeave();
	});

	// Zooming out past the native zoom with the pointer still over the surface
	// fires no mouseleave; drop the hover there so no per-cell highlight or
	// tooltip lingers over an aggregate block.
	$effect(() => {
		const m = map;
		if (!m) return;
		const drop = () => {
			if (isAggregateAtZoom(grainLayer?.native_min_zoom, m.getZoom())) onLeave();
		};
		m.on('zoomend', drop);
		return () => {
			m.off('zoomend', drop);
		};
	});

	// Report the live camera zoom so the page can gate the overview legend
	// note. `zoomend` (not `zoom`) — the note flips at one threshold, so
	// per-frame updates buy nothing.
	$effect(() => {
		const m = map;
		if (!m || !onZoom) return;
		const report = () => onZoom(m.getZoom());
		report();
		m.on('zoomend', report);
		return () => {
			m.off('zoomend', report);
		};
	});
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
	{dataAttributions}
>
	<!-- Inputs first: lower in the draw order, so the indicator surface paints on
		 top of the context it was computed from. -->
	{#if manifestLayers.length}
		<ManifestLayers
			{projectId}
			{map}
			layers={manifestLayers}
			version={manifestVersion}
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
				bind:source={gridSource}
				{tiles}
				minzoom={zoom.minzoom}
				maxzoom={zoom.maxzoom}
				promoteId={{ [grain]: 'id' }}
			>
				<!-- One surface. A CircleLayer branch for `sample_point` lived here while
					 points were paintable; that grain is a compute intermediate now, so the
					 fork had no reachable second arm. The Explore view still renders points —
					 that is a different surface with its own generic circle path. -->
				<FillLayer
					id={`${SRC}:fill`}
					sourceLayer={grain}
					layout={hiddenWhenOff}
					paint={fillPaint}
					onmousemove={onMove}
					onmouseleave={onLeave}
				/>
				<LineLayer
					id={`${SRC}:outline`}
					sourceLayer={grain}
					layout={hiddenWhenOff}
					paint={outlinePaint}
				/>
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
			version={manifestVersion}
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
