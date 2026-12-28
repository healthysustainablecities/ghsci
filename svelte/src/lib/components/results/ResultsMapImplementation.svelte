<script lang="ts">
	// The map implementation: paints the selected metric over the grid — the
	// portal's one map grain — as the result set's value raster, classed by the ONE
	// ChoroplethScale the legend uses. Reuses the shared basemap, the AOI region
	// depiction, and the one hover controller.
	import type * as GeoJSON from 'geojson';
	import type { Snippet } from 'svelte';
	import { BackgroundLayer } from 'svelte-maplibre-gl';
	import { SvelteMap } from 'svelte/reactivity';
	import StagedMap from '#lib/components/map/StagedMap.svelte';
	import type { MapBbox } from '#lib/components/map/mapCamera.js';
	import AoiLayer from '#lib/components/map/AoiLayer.svelte';
	import { hoverValue } from '#lib/components/layers/paint.js';
	import { manifestHoverLayers, resolveLayerStyle } from '#lib/components/layers/layerCatalog.js';
	import type { PaintFrame } from '#lib/analysis/resultsController.svelte.js';
	import type { AreaFrame } from '#lib/components/analysis/areaModel.js';
	import AreaChoroplethLayer, { AREA_FILL } from './AreaChoroplethLayer.svelte';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { formatHeadline } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';
	import MapHover from '#lib/components/map/MapHover.svelte';
	import ValueRasterLayer from '#lib/components/map/ValueRasterLayer.svelte';
	import ManifestLayers from '#lib/components/layers/ManifestLayers.svelte';
	import { UNDER_VECTORS } from '#lib/components/layers/surfaces.js';
	import type { LayerManifestEntry } from '#lib/api/layers.js';
	import { creditHtml, projectAttributionQuery } from '#lib/api/attribution.js';
	import type { HoverLayer } from '#lib/components/map/featureHover.svelte.js';
	import type { TooltipDescriptor } from '#lib/components/map/tooltip.js';

	let {
		projectId,
		frame,
		staged = null,
		onTilesReady,
		grain,
		waiting = null,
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
		areas = null,
		layerOpacity = 1,
		controls

		/** The committed frame: the raster carrying its values and how to class them.
		 *  `null` before the first metric loads. */
		/** The next frame, its tiles loading unseen under the committed one. */
		/** The staged raster, by its URL, can be shown. */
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
		/** Paint the indicator surface at all. Off sets its layer to `visibility: none`
		 *  — the input layers underneath are then unobstructed, and nothing hovers
		 *  over them either. The source stays mounted, its tiles kept. */
		/** Pipeline input/reference layers drawn UNDER the result surface, so a user
		 *  can overlay an input on an indicator without leaving the workspace. Empty
		 *  when the caller wants results alone. */
	}: {
		projectId: string;
		frame: PaintFrame | null;
		staged?: PaintFrame | null;
		onTilesReady?: (url: string) => void;
		grain: 'grid_cell';
		waiting?: string | null;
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
		/** The user's areas, coloured by a measure, over everything else. */
		areas?: AreaFrame | null;
		/** The reader's opacity for the indicator surface, 0.1–1 (the legend's ◐). */
		layerOpacity?: number;
		/** Extra buttons in the map's control group (the layers control). */
		controls?: Snippet;
	} = $props();

	// The key the tooltip reads the hovered value from.
	const ATTR = 'v';
	// Where the result surface goes in the draw order: above the inputs, under the
	// areas and the boundary stand-in. A new raster is added at this mark, mounted
	// once, so a metric switch never paints over what was drawn above it.
	const RESULT_SURFACE = 'result-surface';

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

	// The indicator surface sits ON TOP of the input layer of the same grain, so
	// styling that layer and seeing nothing change is indistinguishable from a
	// broken control — the edit did apply, to a layer this one covers. Both read
	// the same per-layer entry, so the panel's one control governs both surfaces.
	//
	// OPACITY only. Colour stays graduated: this layer's whole job is to encode the
	// metric, and a flat colour would erase the thing being shown (the palette is
	// its colour control).
	const grainStyle = $derived(resolveLayerStyle(grain, undefined, prefsStore.prefs));

	// A frame's two rasters have their own `slot`: a card pinned on a square without a
	// result is looked up again among those.
	const rastersOf = (of: PaintFrame | null) => [
		...(of?.noneUrl
			? [
					{
						url: of.noneUrl,
						slot: 'no-result',
						scale: { ...of.scale, breaks: [], colors: of.scale.colors.slice(-1) },
						transparentBelow: null,
						// Its value is a mark: these squares are past every result.
						tooltip: cardOf(of.format && (() => of.format!(Infinity)))
					}
				]
			: []),
		...(of?.rasterUrl
			? [
					{
						url: of.rasterUrl,
						slot: 'result',
						scale: of.scale,
						transparentBelow: of.transparentBelow,
						tooltip: cardOf(of.format)
					}
				]
			: [])
	];
	const shownRasters = $derived(rastersOf(frame));
	const nextRasters = $derived(rastersOf(staged));
	// By URL: a staged raster that is committed is the same layer, shown. The shown ones
	// keep their cards while others are staged.
	const rasters = $derived([
		...shownRasters.map((raster) => ({ ...raster, shown: true })),
		...nextRasters
			.filter(({ url }) => !shownRasters.some((one) => one.url === url))
			.map((raster) => ({ ...raster, shown: false }))
	]);

	// The hovered cell's card: the raster reports a painted cell's value as `v`. The
	// unit is read with the title, not in `format`: a pinned card keeps its descriptor
	// while the next metric's raster comes.
	function cardOf(reading?: (value: number) => string): TooltipDescriptor {
		const unit = metricUnit;
		return {
			title: metricLabel,
			fields: [
				{
					key: ATTR,
					label: m.map_tooltip_value(),
					format: (value) => {
						if (reading) return reading(Number(value));
						const formatted = formatHeadline(Number(value), unit);
						return unit ? `${formatted} ${unit}` : formatted;
					}
				}
			]
		};
	}

	// The map's hover set: the areas, the rasters (the result surface and any
	// raster input, which register themselves here while they show), then the
	// visible vector inputs. Draw order decides: a result cell wins over the inputs
	// under it, and one with no value lets them answer.
	let readPoints = $state.raw<[number, number][]>([]);
	const rasterHover = new SvelteMap<string, HoverLayer>();
	const hoverLayers = $derived.by(() => {
		const entries: [string, HoverLayer][] = [];
		if (areas && !areas.summary.file_overlaps) {
			const { slug, label, unitLabel } = areas.measure;
			const { format } = areas;
			entries.unshift([
				AREA_FILL,
				{
					tooltip: {
						title: (props) => String(props.name ?? ''),
						fields: [
							{
								key: ATTR,
								label,
								format: (value) =>
									format?.(Number(value)) ??
									`${formatHeadline(Number(value), unitLabel)} ${unitLabel}`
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
		return new Map([...entries, ...rasterHover, ...manifestHoverLayers(manifestLayers)]);
	});
</script>

<StagedMap
	place={projectId}
	contentBounds={regionBounds}
	{credits}
	autoFit
	reveal
	fitKey={projectId}
	loading={regionLoading}
	{waiting}
	showFitControl
	showStyleControl
	showNavigationControl
	{controls}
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
			hover={rasterHover}
		/>
	{/if}
	<BackgroundLayer id={RESULT_SURFACE} layout={{ visibility: 'none' }} />

	<!-- The committed rasters, and the staged ones at opacity 0, which makes MapLibre
		 load its tiles. Kept mounted while hidden, so showing it again reuses them. -->
	{#each rasters as raster (raster.url)}
		<ValueRasterLayer
			url={raster.url}
			scale={raster.scale}
			transparentBelow={raster.transparentBelow}
			opacity={raster.shown ? grainStyle.opacity * layerOpacity : 0}
			hoverSlot={raster.slot}
			beforeId={RESULT_SURFACE}
			{visible}
			tooltip={raster.tooltip}
			hover={raster.shown ? rasterHover : undefined}
			onReady={raster.shown ? undefined : onTilesReady}
			readPoints={raster.shown ? undefined : readPoints}
		/>
	{/each}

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

	<MapHover layers={hoverLayers} onRead={(points) => (readPoints = points)} />
</StagedMap>
