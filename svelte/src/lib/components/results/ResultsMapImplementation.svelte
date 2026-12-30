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
	import BasemapNames from '#lib/components/map/BasemapNames.svelte';
	import { mapRasters } from '#lib/choropleth/index.js';
	import { hoverValue } from '#lib/components/layers/paint.js';
	import { manifestHoverLayers } from '#lib/components/layers/layerCatalog.js';
	import type { PaintFrame } from '#lib/analysis/resultsController.svelte.js';
	import type { AreaFrame } from '#lib/components/analysis/areaModel.js';
	import AreaChoroplethLayer, { AREA_FILL } from './AreaChoroplethLayer.svelte';
	import { formatHeadline } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';
	import MapHover from '#lib/components/map/MapHover.svelte';
	import ValueRasterLayer from '#lib/components/map/ValueRasterLayer.svelte';
	import ManifestLayers from '#lib/components/layers/ManifestLayers.svelte';
	import { withUnit } from '#lib/components/layers/shareText.js';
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
		cover = null,
		controls
	}: {
		projectId: string;
		/** The committed frame: the raster carrying its values and how to class them.
		 *  `null` before the first metric loads. */
		frame: PaintFrame | null;
		/** The next frame, its tiles loading unseen under the committed one. */
		staged?: PaintFrame | null;
		/** The staged raster, by its URL, can be shown. */
		onTilesReady?: (url: string) => void;
		/** What the map waits for, said over it (`BaseMap`); the committed frame stays. */
		waiting?: string | null;
		metricLabel?: string;
		metricUnit?: string;
		/** What the map frames: one stable target, so a metric switch never moves the
		 *  camera. */
		regionBounds?: MapBbox | null;
		/** The region geometry is still being fetched (gates the reveal fallback). */
		regionLoading?: boolean;
		/** False while a subprocess holds the project DB, when the geojson endpoint 409s:
		 *  neither region draw, the manifest's own entry or the stand-in, may ask. */
		regionFetchable?: boolean;
		/** Draw the stand-in boundary. TRUE only when the manifest carries no `region`
		 *  entry — with one, the Input layers checkbox is the single control over the
		 *  boundary, and unchecking it must not draw it here instead. */
		regionFallback?: boolean;
		/** The boundary to draw when the real one cannot be fetched, so a rebuild still
		 *  shows where the study area is. */
		regionFallbackGeometry?: GeoJSON.Geometry | null;
		/** Paint the indicator surface at all. Off, nothing hovers over it either, and
		 *  the source stays mounted, its tiles kept. */
		visible?: boolean;
		/** The input layers, drawn UNDER the result surface. */
		manifestLayers?: (LayerManifestEntry & { visible: boolean })[];
		manifestVersion?: string | null;
		/** The user's areas, coloured by a measure, over everything else. */
		areas?: AreaFrame | null;
		/** The reader's opacity for the indicator surface, 0.1–1 (the legend's ◐). */
		layerOpacity?: number;
		/** On a phone, how much of the map the page covers at the top and the foot, in px:
		 *  the study area is framed between them. Null: nothing. */
		cover?: { top: number; bottom: number } | null;
		/** Extra buttons in the map's control group (the layers control). */
		controls?: Snippet;
	} = $props();

	/** Room around the study area on a phone; a wider map has the camera's own. */
	const PHONE_MARGIN = 24;
	const framing = $derived(
		cover && {
			padding: {
				top: cover.top + PHONE_MARGIN,
				bottom: cover.bottom + PHONE_MARGIN,
				left: PHONE_MARGIN,
				right: PHONE_MARGIN
			}
		}
	);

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

	const rastersOf = (of: PaintFrame | null) =>
		of
			? mapRasters(of.rasterUrl, of.noneUrl, of.scale).map((raster) => ({
					...raster,
					transparentBelow: of.transparentBelow,
					tooltip: cardOf(
						// A square without a result holds a mark: it is past every result.
						of.format && raster.slot === 'no-result' ? () => of.format!(Infinity) : of.format
					)
				}))
			: [];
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
						return withUnit(Number(value), unit);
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
			entries.push([
				AREA_FILL,
				{
					tooltip: {
						title: (props) => String(props.name ?? ''),
						fields: [
							{
								key: ATTR,
								label,
								format: (value) => format?.(Number(value)) ?? withUnit(Number(value), unitLabel)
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
	controlsSide="right"
	controlsTop={cover && cover.top + 8}
	attributionPosition={cover ? 'bottom-left' : 'bottom-right'}
	autoFitOptions={framing ?? undefined}
	fitOptions={framing ?? undefined}
	{controls}
>
	<!-- Where a raster input goes in the draw order. A layer switched on later is
		 added on top of the map, and a picture of the whole city there would hide
		 every line, point and result; it is placed before this mark, which is mounted
		 first and always, so it is under all of them. -->
	<BackgroundLayer id={UNDER_VECTORS} layout={{ visibility: 'none' }} />

	<BasemapNames />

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
			opacity={raster.shown ? layerOpacity : 0}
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

	<!-- Before the first run, or while one is being rebuilt, there is no `region` entry
		 to toggle: the draft preview keeps the study area on screen. -->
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
