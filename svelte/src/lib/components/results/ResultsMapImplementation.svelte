<script lang="ts">
	// The map implementation: paints the selected metric as a choropleth over the
	// grid — the portal's one map grain — classed by the ONE ChoroplethScale the
	// legend uses. Every frame paints from a tile attribute named by the metric's
	// slug: the baked archive's when it carries the result set, the dynamic route's
	// (`?indicator=`) otherwise. Reuses the shared basemap, the AOI region
	// depiction, and the choropleth expressions from paint.ts.
	import type * as GeoJSON from 'geojson';
	import type { Map as MlMap, FillLayerSpecification, LineLayerSpecification } from 'maplibre-gl';
	import { untrack } from 'svelte';
	import { BackgroundLayer, VectorTileSource, FillLayer, LineLayer } from 'svelte-maplibre-gl';
	import BaseMap from '#lib/components/map/BaseMap.svelte';
	import type { MapBbox } from '#lib/components/map/mapCamera.js';
	import AoiLayer from '#lib/components/map/AoiLayer.svelte';
	import { choroplethFillPaint, hoverValue } from '#lib/components/layers/paint.js';
	import {
		manifestHoverLayers,
		sourceZoomRange,
		resolveLayerStyle
	} from '#lib/components/layers/layerCatalog.js';
	import { ensurePmtilesProtocol } from '#lib/components/layers/pmtilesProtocol.js';
	import type { PaintFrame } from '#lib/analysis/resultsController.svelte.js';
	import type { AreaFrame } from '#lib/components/analysis/areaModel.js';
	import AreaChoroplethLayer, { AREA_FILL } from './AreaChoroplethLayer.svelte';
	import { choroplethOpacityExpr } from './choroplethOpacity';
	import { whenSourceReady } from './sourceSwap';
	import { browser } from '$app/env';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { formatHeadline } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import MapHover from '#lib/components/map/MapHover.svelte';
	import ManifestLayers from '#lib/components/layers/ManifestLayers.svelte';
	import { UNDER_VECTORS } from '#lib/components/layers/surfaces.js';
	import type { LayerManifestEntry } from '#lib/api/layers.js';
	import { creditHtml, projectAttributionQuery } from '#lib/api/attribution.js';
	import type { HoverLayer } from '#lib/components/map/featureHover.svelte.js';
	import type { TooltipDescriptor } from '#lib/components/map/tooltip.js';

	let {
		projectId,
		grainLayer,
		frame,
		staged = null,
		onTilesReady,
		onUnavailable,
		grain,
		pending = false,
		metricLabel = m.map_tooltip_value(),
		metricUnit = '',
		regionBounds = null,
		regionLoading = false,
		regionFetchable = true,
		regionFallback = false,
		regionFallbackGeometry = null,
		visible = true,
		manifestLayers = [],
		manifestVersion = null,
		coverageGate = null,
		areas = null

		/** The manifest entry for the grain being painted — the zoom range and the
		 *  native zoom. `null` before the manifest resolves. */
		/** The committed frame: the tiles carrying its values and how to class them.
		 *  `null` before the first metric loads. */
		/** The next frame while its tiles differ from the committed one's. It loads
		 *  into the idle source, invisible, and `onTilesReady` reports when every
		 *  tile in view is in; the caller then commits it, and the two sources swap
		 *  in one tick — a double buffer, so a switch never paints a blank map. */
		/** Whether the committed frame's tiles cannot be served yet (409: the grid's
		 *  block pyramid is still being built). They are asked for again meanwhile. */
		/** A newer metric is loading; dim the choropleth — the previous frame stays
		 *  painted until the new one is ready, then swaps. */
		/** The UNBUFFERED analysis region's bounds — the map frames exactly the
		 *  region it depicts (single stable target, so metric/grain switches never
		 *  move the camera). */
		/** The region geometry is still being fetched (gates the reveal fallback). */
		/** False while the project DB is held by a subprocess — the geojson endpoint
		 *  409s then, so the AOI layer must not ask. Reaches BOTH region draws: the
		 *  manifest's own entry (via ManifestLayers, the path that actually fetches
		 *  during a rebuild) and the stand-in below. */
		/** Draw the stand-in boundary. TRUE only when the manifest carries no `region`
		 *  entry — with one, the Input layers checkbox is the single control over the
		 *  boundary and this must stay off, or unchecking it would draw here instead. */
		/** Boundary to draw when the real region geojson can't be fetched, so a
		 *  rebuild still shows where the study area is. */
		/** Paint the indicator surface at all. Off sets its layers to `visibility: none`
		 *  — the input layers underneath are then unobstructed, and nothing hit-tests
		 *  over them either, which an opacity-0 layer would still do. The SOURCES stay
		 *  mounted; see `slotLayout` for why unmounting one does not work. */
		/** Pipeline input/reference layers drawn UNDER the result surface, so a user
		 *  can overlay an input on an indicator without leaving the workspace. Empty
		 *  when the caller wants results alone. */
	}: {
		projectId: string;
		grainLayer: LayerManifestEntry | null;
		frame: PaintFrame | null;
		staged?: PaintFrame | null;
		onTilesReady?: (url: string) => void;
		onUnavailable?: (unavailable: boolean) => void;
		grain: 'grid_cell';
		pending?: boolean;
		metricLabel?: string;
		metricUnit?: string;
		regionBounds?: MapBbox | null;
		regionLoading?: boolean;
		regionFetchable?: boolean;
		regionFallback?: boolean;
		regionFallbackGeometry?: GeoJSON.Geometry | null;
		visible?: boolean;
		manifestLayers?: (LayerManifestEntry & { visible: boolean })[];
		manifestVersion?: string | null;
		/** The built methodology's transit coverage gate: a stop's card states what the
		 *  frequent-service indicators count. */
		coverageGate?: number | null;
		/** The user's areas, coloured by a measure, over everything else. */
		areas?: AreaFrame | null;
	} = $props();

	// The key the tooltip reads the hovered value from.
	const ATTR = 'v';
	// The result surface gets its OWN sources + layer ids. They used to be bare
	// `${grain}:fill` etc, which collide with the manifest layer of the same slug —
	// `grid_cell` is both an input layer and the usual result grain — so MapLibre
	// threw "Layer already exists" and one of the two silently failed to render.
	// Sharing the input layer's SOURCE as well is slower: a metric switch would
	// re-lay out both layers (reports/RESULTS_MAP_SOURCES_BENCH_2026-10-02.md). The
	// sources share their archive fetches in `pmtilesProtocol` instead.
	const SRC = $derived(`result-mvt-${grain}`);
	const slotId = (slot: number) => `${SRC}-${slot}`;
	const NO_PAINT_TRANSITION = { duration: 0, delay: 0 };

	const zoom = $derived(grainLayer ? sourceZoomRange(grainLayer) : { minzoom: 0, maxzoom: 14 });

	let map = $state<MlMap>();

	// The data the map draws, credited as the report and the downloads credit it.
	const attribution = projectAttributionQuery(
		() => projectId,
		() => manifestVersion
	);
	const credits = $derived(
		(attribution.data?.credits ?? []).map((credit) =>
			creditHtml(credit, {
				licence: m.map_credit_licence(),
				licenceNotStated: m.map_credit_licence_not_stated()
			})
		)
	);

	// Two sources, a double buffer. The ACTIVE one shows the committed frame. A
	// frame whose tiles differ loads into the other one, STAGING: drawn at layer
	// opacity 0, so MapLibre loads its tiles in view, with the frame's own paint, so
	// the commit changes only data-constant properties — the layer opacities and
	// visibility — and re-lays out nothing. A frame on the SAME tiles (two metrics
	// the archive bakes) is a paint change on the active source, as it always was.
	// The idle source keeps its tiles and paint, so switching back is instant.
	let slots = $state.raw<(PaintFrame | null)[]>([null, null]);
	let active = $state(0);
	let staging = $state<number | null>(null);
	$effect(() => {
		const committed = frame;
		const next = staged;
		untrack(() => {
			const updated = [...slots];
			if (committed) {
				const holder = updated.findIndex((slot) => slot?.tiles[0] === committed.tiles[0]);
				active = holder >= 0 ? holder : active;
				updated[active] = committed;
			}
			staging = next && next.tiles[0] !== committed?.tiles[0] ? 1 - active : null;
			if (staging !== null) updated[staging] = next;
			slots = updated;
		});
	});

	// Ask again for the staging source whenever its tiles or paint change: a new
	// paint re-lays out its tiles, so they are not ready until that is done too.
	$effect(() => {
		const m = map;
		const slot = staging;
		const paint = slot === null ? null : slots[slot];
		if (!m || slot === null || !paint) return;
		const url = paint.tiles[0];
		return whenSourceReady(m, slotId(slot), () => onTilesReady?.(url));
	});

	// Tiles the server could not serve yet (409: the grid's block pyramid is still
	// being built) or in time (503). MapLibre keeps a failed tile failed while it
	// stays in view, so ask for those again, backing off to a minute. A 409 is also
	// said out loud while its tiles are the committed frame's — a failed tile counts
	// as loaded, so a staged frame commits with it — until one of them loads.
	let unavailableUrl = $state<string | null>(null);
	const unavailable = $derived(!!frame && unavailableUrl === frame.tiles[0]);
	$effect(() => onUnavailable?.(unavailable));
	$effect(() => {
		const m = map;
		if (!m) return;
		type TileEvent = {
			type: string;
			sourceId?: string;
			error?: { status?: number };
			tile?: { tileID?: { canonical?: { x: number; y: number; z: number } } };
		};
		// Per source, outside Svelte's reactivity: nothing renders from it.
		const retries: Record<
			string,
			{ ids: { x: number; y: number; z: number }[]; delay: number; timer: number | null }
		> = {};
		const urlOf = (sourceId: string | undefined) =>
			sourceId === slotId(0)
				? slots[0]?.tiles[0]
				: sourceId === slotId(1)
					? slots[1]?.tiles[0]
					: undefined;
		const onError = (event: TileEvent) => {
			const status = event.error?.status;
			const tileId = event.tile?.tileID?.canonical;
			const url = urlOf(event.sourceId);
			if (!url || (status !== 409 && status !== 503) || !tileId) return;
			const sourceId = event.sourceId!;
			if (status === 409) unavailableUrl = url;
			const retry = (retries[sourceId] ??= { ids: [], delay: 2_000, timer: null });
			retry.ids.push({ x: tileId.x, y: tileId.y, z: tileId.z });
			retry.timer ??= window.setTimeout(() => {
				const ids = retry.ids;
				retry.ids = [];
				retry.timer = null;
				retry.delay = Math.min(retry.delay * 2, 60_000);
				if (m.getSource(sourceId)) m.refreshTiles(sourceId, ids);
			}, retry.delay);
		};
		const onData = (event: TileEvent) => {
			const url = urlOf(event.sourceId);
			if (!event.tile || !url) return;
			const retry = retries[event.sourceId!];
			if (retry) retry.delay = 2_000;
			if (url === unavailableUrl) unavailableUrl = null;
		};
		m.on('error', onError);
		m.on('sourcedata', onData);
		return () => {
			m.off('error', onError);
			m.off('sourcedata', onData);
			for (const retry of Object.values(retries))
				if (retry.timer !== null) clearTimeout(retry.timer);
		};
	});

	if (browser) ensurePmtilesProtocol();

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

	// Dim the whole choropleth while a newer metric loads (we're showing the previous
	// frame). Layer-wide, so it is the layer's opacity: changing a per-feature paint
	// expression makes MapLibre re-lay out every loaded tile, and the dim toggling
	// twice per switch doubled that work.
	const dim = $derived(pending ? 0.45 : 1);

	// Opacity carries the visibility rules (no value, below the empty floor) next to
	// the hover override; see choroplethOpacity.ts. It rides the paint props rather
	// than being pushed imperatively after mount: the push raced layer creation, and
	// the layer kept the plain 0.85 from `choroplethFillPaint` — every
	// zero-population cell painted on the density map. The OUTLINE takes the same
	// expression at full base opacity, or it would draw a mesh of hairlines over
	// cells whose fill is invisible.
	function paintOf(slot: PaintFrame, layerOpacity: number) {
		const base = choroplethFillPaint(
			slot.attribute,
			slot.scale,
			grainStyle.opacity,
			zoomScaling,
			themeStore.resolved
		);
		const opacity = (baseOpacity: number) =>
			choroplethOpacityExpr({ attr: slot.attribute, base: baseOpacity, hideBelow: slot.hideBelow });
		return {
			fill: {
				...base.fill,
				'fill-opacity': opacity(grainStyle.opacity),
				'fill-opacity-transition': NO_PAINT_TRANSITION,
				'fill-layer-opacity': layerOpacity,
				'fill-layer-opacity-transition': NO_PAINT_TRANSITION
			} satisfies FillLayerSpecification['paint'],
			outline: {
				...base.outline,
				'line-opacity': opacity(1),
				'line-opacity-transition': NO_PAINT_TRANSITION,
				'line-layer-opacity': layerOpacity,
				'line-layer-opacity-transition': NO_PAINT_TRANSITION
			} satisfies LineLayerSpecification['paint']
		};
	}
	const slotPaints = $derived(
		slots.map((slot, index) => slot && paintOf(slot, index === active ? dim : 0))
	);
	// Hiding the surface hides its LAYERS; the sources stay mounted. Unmounting a
	// source was the obvious reading of "off", and it does not work: MapLibre never
	// re-requests tiles for a re-added source (`isSourceLoaded` false, zero source
	// features), so the surface came back permanently blank. `visibility: none` is
	// also excluded from hit-testing. The staging source must stay VISIBLE (at
	// opacity 0): MapLibre loads no tiles for a source whose layers are all hidden.
	// The idle one is hidden, so it loads nothing while the map moves, and so is the
	// active one while no frame is committed (a recompute drops the frame).
	function slotLayout(index: number): { visibility: 'visible' | 'none' } {
		const shown = (index === active && visible && !!frame) || index === staging;
		return { visibility: shown ? 'visible' : 'none' };
	}

	// A hit always carries a finite number: `resolve` makes anything else a miss.
	const tooltipDescriptor = $derived<TooltipDescriptor>({
		title: metricLabel,
		fields: [
			{
				key: ATTR,
				label: m.map_tooltip_value(),
				format: (value) => {
					const formatted = formatHeadline(Number(value), metricUnit);
					return metricUnit ? `${formatted} ${metricUnit}` : formatted;
				}
			}
		]
	});

	// The map's hover set: the visible result cells, then the visible input layers
	// under them. Hits come topmost first, so a result cell wins, and one with
	// nothing painted is a miss that lets the input layer below answer. A hidden
	// surface leaves the set; the staging source is never in it.
	const RESULT_FILL = $derived(`${slotId(active)}:fill`);
	const hoverLayers = $derived.by(() => {
		const entries: [string, HoverLayer][] = [];
		const painted = slots[active];
		if (visible && frame && painted) {
			entries.push([
				RESULT_FILL,
				{
					tooltip: tooltipDescriptor,
					nativeMinZoom: grainLayer?.native_min_zoom,
					resolve: (feature) => {
						const value = hoverValue(feature, painted.attribute, {
							hideBelowValue: painted.hideBelow
						});
						return value === null ? null : { [ATTR]: value };
					}
				}
			]);
		}
		if (areas && !areas.summary.file_overlaps) {
			const { slug, label, unitLabel } = areas.measure;
			entries.unshift([
				AREA_FILL,
				{
					tooltip: {
						title: (props) => String(props.name ?? ''),
						fields: [
							{
								key: ATTR,
								label,
								format: (value) => `${formatHeadline(Number(value), unitLabel)} ${unitLabel}`
							},
							{
								key: 'area_population',
								label: m.legend_column_people(),
								format: (value) => formatHeadline(Number(value), 'people')
							}
						]
					},
					resolve: (feature) => {
						const value = hoverValue(feature, slug);
						return value === null ? null : { ...feature.properties, [ATTR]: value };
					}
				}
			]);
		}
		return new Map([...entries, ...manifestHoverLayers(manifestLayers, coverageGate)]);
	});
</script>

<BaseMap
	bind:map
	contentBounds={regionBounds}
	{credits}
	autoFit
	reveal
	fitKey={projectId}
	loading={regionLoading}
	showFitControl
	showStyleControl
	showNavigationControl
>
	<!-- Where a raster input goes in the draw order. A layer switched on later is
		 added on top of the map, and a picture of the whole city there would hide
		 every line, point and result; it is placed before this mark, which is mounted
		 first and always, so it is under all of them. -->
	<BackgroundLayer id={UNDER_VECTORS} layout={{ visibility: 'none' }} />

	<!-- Inputs first: lower in the draw order, so the indicator surface paints on
		 top of the context it was computed from. -->
	{#if manifestLayers.length}
		<ManifestLayers
			{projectId}
			layers={manifestLayers}
			version={manifestVersion}
			{regionFetchable}
			{regionFallbackGeometry}
		/>
	{/if}

	<!-- Keyed on the grain so the sources and their layers mount and unmount as
		 ONE unit. svelte-maplibre-gl freezes a source's id with untrack() at mount,
		 so without this a grain switch left the real source named for the old grain
		 while hover addressed the new one. -->
	{#key grain}
		{#each slots as slot, index (index)}
			{@const paint = slotPaints[index]}
			{#if slot && paint}
				<!-- promoteId lifts the tile feature's `id` property (the feature uuid; a
					 block's lowest member id) to the MapLibre feature id, which is what
					 hover highlighting addresses. -->
				<VectorTileSource
					id={slotId(index)}
					tiles={slot.tiles}
					minzoom={zoom.minzoom}
					maxzoom={zoom.maxzoom}
					promoteId={{ [grain]: 'id' }}
				>
					<FillLayer
						id={`${slotId(index)}:fill`}
						sourceLayer={grain}
						layout={slotLayout(index)}
						paint={paint.fill}
					/>
					<LineLayer
						id={`${slotId(index)}:outline`}
						sourceLayer={grain}
						layout={slotLayout(index)}
						paint={paint.outline}
					/>
				</VectorTileSource>
			{/if}
		{/each}
	{/key}

	{#if areas}
		<AreaChoroplethLayer frame={areas} />
	{/if}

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

	<MapHover layers={hoverLayers} />
</BaseMap>
