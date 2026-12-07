<script lang="ts">
	// One raster-transport layer: a satellite composite's band, drawn from its
	// values. The server sends the numbers (`layerRasterQuery`); they are classified
	// and coloured here with the kit every choropleth uses, so the palette, the
	// classes and the legend (`RasterLegend`) are the reader's, and the pointer
	// reads the pixel it is on.
	//
	// The picture is a MapLibre canvas source: one canvas and its four corners. The
	// server warped the band to the map's projection, so the corners are exact, and
	// `nearest` keeps a pixel a pixel at every zoom instead of blurring neighbours.
	//
	// It is added to the map by hand, not through svelte-maplibre-gl's components.
	// Those carry every source they own into the next style when the basemap
	// changes, and MapLibre refuses a style that holds a canvas source, so the
	// change would not happen. (An image source would be legal there, but it fetches
	// its address, and the content security policy rightly refuses `data:`.) Left
	// out of the next style, the picture is simply put back once that style is in.
	import { untrack } from 'svelte';
	import { getMapContext, Popup } from 'svelte-maplibre-gl';
	import type { Map as MaplibreMap, MapMouseEvent } from 'maplibre-gl';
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
	import { cornersOf, paintRaster, rasterValues, valueAt } from './raster';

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
	const grid = $derived(raster.data ?? null);
	const values = $derived(grid ? rasterValues(grid) : []);
	const scale = $derived(rasterScale(layer.type_slug, layer.value_unit, prefsStore.prefs, values));
	// The scale as text: a preference that does not move it (this layer's opacity,
	// another layer's colour) then paints nothing again.
	const scaleKey = $derived(scale ? JSON.stringify(scale) : '');
	const opacity = $derived(
		resolveLayerStyle(layer.type_slug, layer.color, prefsStore.prefs).opacity
	);

	const picture = $derived.by(() => {
		if (!grid || !scaleKey) return null;
		const painted = untrack(() => scale);
		if (!painted) return null;
		const canvas = document.createElement('canvas');
		canvas.width = grid.width;
		canvas.height = grid.height;
		const pixels = new ImageData(grid.width, grid.height);
		pixels.data.set(paintRaster(grid, painted));
		canvas.getContext('2d')?.putImageData(pixels, 0, 0);
		return { canvas, coordinates: cornersOf(grid) };
	});

	const mapContext = getMapContext();
	const sourceId = $derived(layer.type_slug);
	const layerId = $derived(`${layer.type_slug}:raster`);

	$effect(() => {
		const map = mapContext.map;
		if (!map || !picture) return;
		const shown = picture;
		const source = sourceId;
		const id = layerId;
		const put = (target: MaplibreMap) => {
			if (!target.style?._loaded || target.getSource(source)) return;
			target.addSource(source, {
				type: 'canvas',
				canvas: shown.canvas,
				coordinates: shown.coordinates,
				animate: false
			});
			target.addLayer(
				{
					id,
					type: 'raster',
					source,
					paint: {
						'raster-opacity': untrack(() => opacity),
						'raster-resampling': 'nearest',
						'raster-fade-duration': 0
					}
				},
				target.getLayer(beforeId) ? beforeId : undefined
			);
		};
		const again = () => put(map);
		mapContext.waitForStyleLoaded(put);
		// A new basemap is a new style without this picture: put it back.
		map.on('styledata', again);
		return () => {
			map.off('styledata', again);
			if (!map.style) return;
			if (map.getLayer(id)) map.removeLayer(id);
			if (map.getSource(source)) map.removeSource(source);
		};
	});

	$effect(() => {
		const value = opacity;
		const map = mapContext.map;
		if (picture && map?.getLayer(layerId)) map.setPaintProperty(layerId, 'raster-opacity', value);
	});

	// The value under the pointer, unless a line, a point or a cell drawn above is
	// under it too: that feature's own card is the answer there (`MapHover`). Paint
	// layers are named `<source>:<kind>` (`paintLayerIds`); the boundary is one of
	// them and has nothing to say of a pixel.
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
					.some(({ layer: hit }) => hit.id.includes(':') && !hit.id.startsWith('region'));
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
			<span class="text-muted-foreground">
				{CATALOG_BY_SLUG[layer.type_slug]?.name ?? layer.name}
			</span>
			<span class="ml-2 font-medium tabular-nums">
				{formatRasterValue(read.value, layer.value_unit)}
			</span>
		</div>
	</Popup>
{/if}
