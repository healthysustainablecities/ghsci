<script lang="ts">
	// Graduated legend for a choropleth MANIFEST layer (e.g. grid cells by
	// population). A thin wrapper over the generic GraduatedLegend: it builds the SAME
	// scale the map paints from the layer's global value summary
	// (`choropleth_stats.percentiles`, on the manifest) under the shared classification
	// + palette prefs — so legend and map can't drift, and it's transport-agnostic (no
	// geometry fetch). Keeps the Explore layer-panel's `pl-6` indent.
	import { type LayerManifestEntry } from '$lib/api/layers';
	import { choroplethScale } from '$lib/choropleth';
	import { paletteRamp } from './palettes';
	import { attrLabel, resolveClassification } from './layerCatalog';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import GraduatedLegend from './GraduatedLegend.svelte';

	let { layer }: { layer: LayerManifestEntry } = $props();

	const stats = $derived(layer.choropleth_stats);
	const scale = $derived(
		stats
			? choroplethScale(
					stats.percentiles,
					resolveClassification(layer.type_slug, prefsStore.prefs),
					paletteRamp(
						prefsStore.prefs.palette,
						resolveClassification(layer.type_slug, prefsStore.prefs).classes
					)
				)
			: null
	);
	const label = $derived(stats ? attrLabel(stats.attribute) : '');
</script>

{#if scale}
	<div class="pl-6">
		<GraduatedLegend {scale} {label} />
	</div>
{/if}
