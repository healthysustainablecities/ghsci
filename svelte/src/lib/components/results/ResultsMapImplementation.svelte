<script lang="ts">
	// The map implementation: paints the selected metric over the grid — the
	// portal's one map grain — as the result set's value raster, classed by the ONE
	// ChoroplethScale the legend uses. Reuses the shared basemap, the AOI region
	// depiction, and the one hover controller.
	import type * as GeoJSON from 'geojson';
	import { BackgroundLayer } from 'svelte-maplibre-gl';
	import { SvelteMap } from 'svelte/reactivity';
	import BaseMap from '#lib/components/map/BaseMap.svelte';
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
		areas = null,
		threshold = null,
		onThresholdApplied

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
		/** A distance threshold to paint the surface at (Explore on an access card). */
		threshold?: number | null;
		/** Whether the map paints `threshold` now (zoomed in far enough). */
		onThresholdApplied?: (applied: boolean) => void;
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

	// Dim the whole choropleth while a newer metric loads (we're showing the previous
	// frame).
	const dim = $derived(pending ? 0.45 : 1);

	// By URL: a staged raster that is committed is the same layer, shown.
	const rasters = $derived(
		[frame, staged].flatMap((each) => (each?.rasterUrl ? [{ ...each, url: each.rasterUrl }] : []))
	);

	// The hovered cell's card: the raster reports a painted cell's value as `v`. The
	// unit is read with the title, not in `format`: a pinned card keeps its descriptor
	// while the next metric's raster comes.
	const tooltipDescriptor = $derived.by<TooltipDescriptor>(() => {
		const unit = metricUnit;
		return {
			title: metricLabel,
			fields: [
				{
					key: ATTR,
					label: m.map_tooltip_value(),
					format: (value) => {
						const formatted = formatHeadline(Number(value), unit);
						return unit ? `${formatted} ${unit}` : formatted;
					}
				}
			]
		};
	});

	// The map's hover set: the areas, the rasters (the result surface and any
	// raster input, which register themselves here while they show), then the
	// visible vector inputs. Draw order decides: a result cell wins over the inputs
	// under it, and one with no value lets them answer.
	const rasterHover = new SvelteMap<string, HoverLayer>();
	const hoverLayers = $derived.by(() => {
		const entries: [string, HoverLayer][] = [];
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
		return new Map([
			...entries,
			...rasterHover,
			...manifestHoverLayers(manifestLayers, coverageGate)
		]);
	});
</script>

<BaseMap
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
			hover={rasterHover}
		/>
	{/if}
	<BackgroundLayer id={RESULT_SURFACE} layout={{ visibility: 'none' }} />

	<!-- The committed raster, and the staged one at opacity 0, which makes MapLibre
		 load its tiles. Kept mounted while hidden, so showing it again reuses them. -->
	{#each rasters as raster (raster.url)}
		{@const shown = raster.url === frame?.rasterUrl}
		<ValueRasterLayer
			url={raster.url}
			scale={raster.scale}
			transparentBelow={raster.transparentBelow}
			opacity={shown ? grainStyle.opacity * dim : 0}
			hoverSlot="result"
			beforeId={RESULT_SURFACE}
			{visible}
			tooltip={tooltipDescriptor}
			hover={shown ? rasterHover : undefined}
			onReady={shown ? undefined : onTilesReady}
			threshold={shown ? threshold : null}
			onThresholdApplied={shown ? onThresholdApplied : undefined}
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

	<MapHover layers={hoverLayers} />
</BaseMap>
