<script lang="ts">
	// One raster-transport layer: a satellite composite's band, drawn from its
	// values. The server sends the numbers (`layerRasterQuery`); they are classified
	// and coloured here with the kit every choropleth uses, so the palette, the
	// classes and the legend (`RasterLegend`) are the reader's, and the pointer
	// reads the pixel it is on.
	//
	// The picture is a MapLibre canvas source: one canvas and its four corners. (An
	// image source would fetch a `data:` address, which the app's content security
	// policy rightly refuses.) The server warped the band to the map's projection,
	// so the corners are exact, and `nearest` keeps a pixel a pixel at every zoom
	// instead of blurring neighbours.
	import { CanvasSource, getMapContext, Popup, RasterLayer } from 'svelte-maplibre-gl';
	import type { MapMouseEvent } from 'maplibre-gl';
	import {
		layerRasterQuery,
		layersManifestQuery,
		type LayerManifestEntry
	} from '#lib/api/layers.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import {
		CATALOG_BY_SLUG,
		formatRasterValue,
		rasterScale,
		resolveLayerStyle
	} from './layerCatalog';
	import { cornersOf, decodeRaster, paintRaster, rasterValues, valueAt } from './raster';

	let {
		projectId,
		layer,
		beforeId
	}: { projectId: string; layer: LayerManifestEntry; beforeId: string } = $props();

	// As GeoJsonLayer: no request while data preparation holds the project's database.
	const manifest = layersManifestQuery(() => projectId);
	const raster = layerRasterQuery(() =>
		manifest.data?.pipeline_running ? null : (layer.raster_url ?? null)
	);
	const grid = $derived(raster.data ? decodeRaster(raster.data) : null);
	const prefs = $derived(prefsStore.prefs);
	const scale = $derived(
		grid ? rasterScale(layer.type_slug, layer.value_unit, prefs, rasterValues(grid)) : null
	);
	const opacity = $derived(resolveLayerStyle(layer.type_slug, layer.color, prefs).opacity);

	const picture = $derived.by(() => {
		if (!grid || !scale) return null;
		const canvas = document.createElement('canvas');
		canvas.width = grid.width;
		canvas.height = grid.height;
		const pixels = new ImageData(grid.width, grid.height);
		pixels.data.set(paintRaster(grid, scale));
		canvas.getContext('2d')?.putImageData(pixels, 0, 0);
		return { canvas, coordinates: cornersOf(grid) };
	});

	// The value under the pointer, unless a line, a point or a cell drawn above is
	// under it too: that feature's own card is the answer there (`MapHover`).
	const mapContext = getMapContext();
	let read = $state<{ lngLat: [number, number]; value: number } | null>(null);
	$effect(() => {
		const map = mapContext.map;
		if (!map || !grid) return;
		const band = grid;
		const onMove = (event: MapMouseEvent) => {
			const value = valueAt(band, event.lngLat.lng, event.lngLat.lat);
			const covered =
				value !== null &&
				map
					.queryRenderedFeatures(event.point)
					.some((feature) => feature.layer.id.includes(':') && feature.source !== layer.type_slug);
			read =
				value === null || covered ? null : { lngLat: [event.lngLat.lng, event.lngLat.lat], value };
		};
		const onLeave = () => (read = null);
		map.on('mousemove', onMove);
		map.on('mouseout', onLeave);
		return () => {
			map.off('mousemove', onMove);
			map.off('mouseout', onLeave);
			read = null;
		};
	});
</script>

{#if picture}
	<!-- Keyed on the picture: a canvas source reads its canvas once (`animate` off). -->
	{#key picture}
		<CanvasSource
			id={layer.type_slug}
			canvas={picture.canvas}
			coordinates={picture.coordinates as never}
			animate={false}
		>
			<RasterLayer
				id={`${layer.type_slug}:raster`}
				{beforeId}
				paint={{
					'raster-opacity': opacity,
					'raster-resampling': 'nearest',
					'raster-fade-duration': 0
				}}
			/>
		</CanvasSource>
	{/key}
{/if}
{#if read}
	<Popup
		lnglat={read.lngLat}
		closeButton={false}
		closeOnClick={false}
		offset={12}
		class="ghsci-tooltip-popup"
	>
		<div
			class="bg-popover text-popover-foreground border-border rounded-lg border px-2.5 py-2 text-xs shadow-md"
			data-testid="raster-value"
		>
			<span class="text-muted-foreground"
				>{CATALOG_BY_SLUG[layer.type_slug]?.name ?? layer.name}</span
			>
			<span class="ml-2 font-medium tabular-nums"
				>{formatRasterValue(read.value, layer.value_unit)}</span
			>
		</div>
	</Popup>
{/if}
