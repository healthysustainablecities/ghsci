<script lang="ts">
	// A raster input layer (Population, a heat input, a satellite composite's band) as a value
	// raster: classed over its TileJSON's percentiles with the reader's palette and
	// classes (`rasterScale`), the scale `RasterLegend` keys with the same fetch.
	import type { SvelteMap } from 'svelte/reactivity';

	import { useRasterTileJson, type LayerManifestEntry } from '#lib/api/layers.js';
	import type { HoverLayer } from '#lib/components/map/featureHover.svelte.js';
	import ValueRasterLayer from '#lib/components/map/ValueRasterLayer.svelte';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { rasterScale, rasterTooltip, resolveLayerStyle } from './layerCatalog';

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
	const scale = $derived(
		tileJson.data ? rasterScale(layer.id, layer.value_unit, tileJson.data.percentiles) : null
	);
	const tooltip = $derived(rasterTooltip(layer));
	const opacity = $derived(
		resolveLayerStyle(layer.id, layer.color, prefsStore.prefs, layer.surface).opacity
	);
</script>

<ValueRasterLayer {url} {scale} {opacity} hoverSlot={layer.id} {beforeId} {tooltip} {hover} />
