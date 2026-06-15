<script lang="ts">
	// Graduated legend for a choropleth MANIFEST layer (e.g. grid cells by
	// population). A thin wrapper over the generic GraduatedLegend: it derives the
	// scale + label from the layer's server-computed `choropleth` metadata (the SAME
	// scale the map paints) and keeps the Explore layer-panel's `pl-6` indent.
	import type { LayerManifestEntry } from '$lib/api/layers';
	import { choroplethScaleFromMeta } from './paint';
	import { paletteRamp } from './palettes';
	import { attrLabel } from './layerCatalog';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import GraduatedLegend from './GraduatedLegend.svelte';

	let { layer }: { layer: LayerManifestEntry } = $props();

	const scale = $derived(
		layer.choropleth
			? choroplethScaleFromMeta(layer.choropleth, paletteRamp(prefsStore.prefs.palette))
			: null
	);
	const label = $derived(layer.choropleth ? attrLabel(layer.choropleth.attribute) : '');
</script>

{#if scale}
	<div class="pl-6">
		<GraduatedLegend {scale} {label} />
	</div>
{/if}
