<script lang="ts">
	// A raster input layer (Population, a satellite composite's band) as a value
	// raster: classed over its TileJSON's percentiles with the reader's palette and
	// classes (`rasterLayerPaint`), the scale `RasterLegend` keys with the same fetch.
	import type { SvelteMap } from 'svelte/reactivity';

	import { rasterTileJsonQuery, type LayerManifestEntry } from '#lib/api/layers.js';
	import type { HoverLayer } from '#lib/components/map/featureHover.svelte.js';
	import ValueRasterLayer from '#lib/components/map/ValueRasterLayer.svelte';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { rasterLayerPaint, rasterTooltip, resolveLayerStyle } from './layerCatalog';

	let {
		layer,
		url,
		beforeId,
		hover
	}: {
		layer: LayerManifestEntry;
		/** The layer's `raster_url`. */
		url: string;
		beforeId: string;
		hover?: SvelteMap<string, HoverLayer>;
	} = $props();

	const tileJson = rasterTileJsonQuery(() => url);
	const paint = $derived(
		tileJson.data &&
			rasterLayerPaint(layer, tileJson.data.percentiles, prefsStore.prefs, projectStore.config)
	);
	const opacity = $derived(
		resolveLayerStyle(layer.type_slug, layer.color, prefsStore.prefs).opacity
	);
</script>

{#if paint?.scale}
	<ValueRasterLayer
		{url}
		scale={paint.scale}
		transparentBelow={paint.transparentBelow}
		{opacity}
		{beforeId}
		tooltip={rasterTooltip(layer)}
		{hover}
	/>
{/if}
