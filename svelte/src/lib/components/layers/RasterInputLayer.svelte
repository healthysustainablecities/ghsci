<script lang="ts">
	// A raster input layer (Population, a heat input, a satellite composite's band) as a value
	// raster: classed over its TileJSON's percentiles with the reader's palette and
	// classes (`rasterLayerPaint`), the scale `RasterLegend` keys with the same fetch.
	import type { SvelteMap } from 'svelte/reactivity';

	import { useRasterTileJson, type LayerManifestEntry } from '#lib/api/layers.js';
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

	const tileJson = useRasterTileJson(() => url);
	const paint = $derived(
		tileJson.data &&
			rasterLayerPaint(layer, tileJson.data.percentiles, prefsStore.prefs, projectStore.config)
	);
	const tooltip = $derived(rasterTooltip(layer));
	const opacity = $derived(
		resolveLayerStyle(layer.id, layer.color, prefsStore.prefs, layer.surface).opacity
	);
</script>

<ValueRasterLayer
	{url}
	scale={paint?.scale ?? null}
	transparentBelow={paint?.transparentBelow}
	{opacity}
	hoverSlot={layer.id}
	{beforeId}
	{tooltip}
	{hover}
/>
